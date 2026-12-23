"""CloudFormation (SAM) deployment driver of the calculator repository.

It deploys the stacks of aws/templates/stacks.json in order. Nothing is created before the platform contract
preflight passed (scripts/contract_check.py): `create_change_set` takes the `PreflightPass` that
`contract_check.require_preflight` returns and refuses to run without one. Before a change set is executed it is
checked by `contract_check.require_safe_change_set`: it stops on any Remove action, on any replacement (True or
Conditional) and on a change caused by a platform contract value. The check reads the complete, paginated
`describe-change-set` result.

Commands:

    deploy   --env dev --github-environment dev [--through UNIT | --only UNIT] [--dry-run]
                                                        read the platform contract, build and package SAM stacks,
                                                        create, check and execute change sets, print outputs and
                                                        summary; --through stops the list after that unit; --only
                                                        deploys that unit alone (proxytarget and alarms, after the
                                                        load balancer exists); --dry-run creates and checks the
                                                        change sets but never executes them (the entry gate of
                                                        prod); the change sets are deleted afterwards
    output   --env dev --unit registry --key RepositoryName  print one stack output
    destroy  --env dev --mode plan|destroy              list, or run the calculator destroy: wait until the load
                                                        balancer and target groups of the application are gone,
                                                        remove the backend registration, delete the stacks of this
                                                        repository in reverse order (the platform is never touched)
    params   --env dev --unit security                  print the parameters a stack would receive
    remove-postgres --env dev --mode plan|destroy       DATA_STORE=dynamodb only: remove what only PostgreSQL uses
                                                        (stacks.json postgresOnly); --stage splits the long run

The environment variable DATA_STORE (postgres, the default, or dynamodb in dev only) picks the data store. With
dynamodb the kept stack history is deployed after registry, rotation and proxytarget are left alone and nothing is
ever removed. The store parameters of the templates (PostgresPresent, HistoryTablePresent, HistoryKeyArn) are set
here, never in a parameter file.

Parameter values come from aws/parameters/<env>.json (the only place with environment values). SUPPORT_EMAIL
fills SupportEmail, and CFN_PARAM_<Name> overrides any parameter (values that live in GitHub). The five
mandatory tags of aws/parameters/<env>.json are applied as stack tags
(CloudFormation propagates them to the resources, so every stack of stacks.json carries all five); a parameter file
without them is refused.

A unit with "onlyIf" in stacks.json is deployed only when the named parameter has the given value; destroy removes
every stack that exists, whatever the parameter says.

It writes to AWS only when run by the pipeline (deploy and destroy). Standard library plus the AWS and SAM CLIs
through subprocess; the preflight reads SSM through scripts/contract_check.py.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from contract_check import (
    ParameterReader,
    PreflightError,
    PreflightPass,
    boto3_reader,
    contract_parameter_names,
    read_parameter_file_tier,
    require_preflight,
    require_safe_change_set,
)
from redaction import redact

REPO_ROOT = Path(__file__).resolve().parents[1]
AWS_DIR = REPO_ROOT / "aws"
STACKS_FILE = AWS_DIR / "templates" / "stacks.json"
BUILD_DIR = REPO_ROOT / ".aws-sam"

ENV_OVERRIDES = {"SupportEmail": "SUPPORT_EMAIL"}
PARAMETER_PREFIX = "CFN_PARAM_"
HIDDEN_PARAMETERS = ("SupportEmail",)
MANDATORY_TAGS = ("team-owner", "project-name", "app-name", "repo-name", "env-type")
NO_CHANGES = (
    "didn't contain changes",
    "No updates are to be performed",
    "submitted information didn't contain",
)
POLL_SECONDS = 15
CHANGE_SET_POLL_SECONDS = 5
CHANGE_SET_TIMEOUT_SECONDS = 20 * 60
COMMAND_TIMEOUT_SECONDS = 5 * 60  # one AWS CLI call
BUILD_TIMEOUT_SECONDS = 30 * 60  # sam build and sam package
# A dry run tolerates a later stack only when its change set cannot be built because a value of an earlier, not yet
# created stack is missing (CloudFormation words them like this); every other failure stops the gate.
MISSING_DEPENDENCY_MARKERS = ("does not exist", "No export named")
STACK_TIMEOUT_SECONDS = 90 * 60
SHARED_RESOURCES_LINE = (
    "Next step in shared-resources: run Deploy DEV there so Route 53 reads the API backend registry again "
    "(the load balancer DNS name changes whenever the environment is recreated)."
)


POSTGRES, DYNAMODB = "postgres", "dynamodb"
POSTGRES_UNITS = ("proxytarget", "rotation")  # whole stacks that only PostgreSQL uses, in the order they are deleted
# A dry run before the history table exists: a well-formed ARN that no change set ever executes
PLACEHOLDER_KEY_ARN = "arn:aws:kms:us-east-2:000000000000:key/00000000-0000-0000-0000-000000000000"
ABSENT_STATES = ("ROLLBACK_COMPLETE", "DELETE_COMPLETE", "REVIEW_IN_PROGRESS")  # complete or empty: no resources


class DeployError(Exception):
    """A stack could not be deployed or checked safely."""


class ContractRefused(DeployError):  # noqa: N818
    """The change set removes or replaces something, or changes a value that the platform contract owns."""


# ---------------------------------------------------------------------------
# CLI helpers
# ---------------------------------------------------------------------------
def run(
    command: list[str], *, check: bool = True, timeout: int = COMMAND_TIMEOUT_SECONDS
) -> subprocess.CompletedProcess[str]:
    try:
        completed = subprocess.run(command, capture_output=True, text=True, check=False, timeout=timeout)  # noqa: S603
    except subprocess.TimeoutExpired as error:
        raise DeployError(f"{' '.join(command[:3])} timed out after {timeout} seconds") from error
    if check and completed.returncode != 0:
        raise DeployError(f"{' '.join(command[:3])} failed: {completed.stderr.strip()[:2000]}")
    return completed


def aws_json(args: list[str], *, check: bool = True) -> Any:
    completed = run(["aws", *args, "--output", "json"], check=check)
    if completed.returncode != 0:
        return None
    return json.loads(completed.stdout) if completed.stdout.strip() else {}


def load_stacks(env: str) -> list[dict[str, Any]]:
    data = json.loads(STACKS_FILE.read_text(encoding="utf-8"))
    entries: list[dict[str, Any]] = data["environments"][env]
    return entries


def kept_stacks(env: str) -> list[dict[str, Any]]:
    """Stacks that no destroy and no owner check reads (stacks.json keptStacks)."""
    data = json.loads(STACKS_FILE.read_text(encoding="utf-8"))
    entries: list[dict[str, Any]] = data.get("keptStacks", {}).get(env, [])
    return entries


def data_store(env: str) -> str:
    store = os.environ.get("DATA_STORE", "").strip() or POSTGRES
    if store not in (POSTGRES, DYNAMODB):
        raise DeployError(f"DATA_STORE must be {POSTGRES} or {DYNAMODB}")
    if store == DYNAMODB and env != "dev":
        raise DeployError(f"DATA_STORE {DYNAMODB} is for dev only")
    return store


def deploy_entries(env: str, store: str) -> list[dict[str, Any]]:
    """The stacks of the environment; with DynamoDB the kept stacks come right after registry."""
    entries = load_stacks(env)
    if store != DYNAMODB:
        return entries
    after = next((i + 1 for i, entry in enumerate(entries) if entry["unit"] == "registry"), len(entries))
    return entries[:after] + kept_stacks(env) + entries[after:]


def limit_stacks(entries: list[dict[str, Any]], through: str | None, only: str | None = None) -> list[dict[str, Any]]:
    """The entries up to and including --through, or just the one named by --only (all when both are None)."""
    if only is not None:
        selected = [entry for entry in entries if entry["unit"] == only]
        if not selected:
            raise DeployError(f"unknown unit {only}: choose one of {', '.join(e['unit'] for e in entries)}")
        return selected
    if through is None:
        return entries
    units = [entry["unit"] for entry in entries]
    if through not in units:
        raise DeployError(f"unknown unit {through}: choose one of {', '.join(units)}")
    return entries[: units.index(through) + 1]


def check_tags(env: str, config: dict[str, Any]) -> None:
    """The five mandatory tags are present and env-type is this environment (they become the tags of every stack)."""
    tags = config.get("Tags")
    name = f"aws/parameters/{env}.json"
    if not isinstance(tags, dict):
        raise DeployError(f"{name} has no Tags block")
    missing = [key for key in MANDATORY_TAGS if not isinstance(tags.get(key), str) or not tags[key].strip()]
    if missing:
        raise DeployError(f"{name} lacks the mandatory tags {missing}")
    if tags["env-type"] != env:
        raise DeployError(f"{name} has Tags env-type '{tags['env-type']}': it must be '{env}'")


def load_parameters(env: str) -> dict[str, Any]:
    """aws/parameters/<env>.json, refused when its EnvType is another environment (prod values never reach dev) or
    when its tags are not the five mandatory ones of this environment."""
    config: dict[str, Any] = json.loads((AWS_DIR / "parameters" / f"{env}.json").read_text(encoding="utf-8"))
    env_type = config.get("Parameters", {}).get("EnvType")
    if env_type != env:
        raise DeployError(f"aws/parameters/{env}.json has EnvType '{env_type}': it must be '{env}'")
    check_tags(env, config)
    return config


def unit_enabled(entry: dict[str, Any], config: dict[str, Any]) -> bool:
    """True unless the entry has an onlyIf condition that the parameter file does not meet."""
    condition = entry.get("onlyIf")
    if not condition:
        return True
    return str(config["Parameters"].get(condition["parameter"])) == str(condition["equals"])


def template_parameters(template: Path) -> dict[str, str | None]:
    """Parameter names of a template and their Default (None when there is none).

    The templates of this repository keep a fixed layout (two-space indentation), so the top-level
    Parameters block is read without a YAML library.
    """
    names: dict[str, str | None] = {}
    inside = False
    current: str | None = None
    for line in template.read_text(encoding="utf-8").splitlines():
        if re.match(r"^\S", line):
            inside = line.startswith("Parameters:")
            current = None
            continue
        if not inside:
            continue
        key = re.match(r"^  ([A-Za-z0-9]+):\s*$", line)
        if key:
            current = key.group(1)
            names[current] = None
            continue
        default = re.match(r'^    Default:\s*"?(.*?)"?\s*$', line)
        if default and current:
            names[current] = default.group(1)
    return names


def stack_parameters(
    env: str, template: Path, store: dict[str, str] | None = None, previous: tuple[str, ...] = ()
) -> list[dict[str, Any]]:
    """Parameters of a change set. `store` wins over every other source; a parameter without a value that the live
    stack has (`previous`) keeps it (UsePreviousValue)."""
    config = load_parameters(env)
    values: dict[str, str] = {k: str(v) for k, v in config["Parameters"].items()}
    for parameter, variable in ENV_OVERRIDES.items():
        if os.environ.get(variable) is not None:
            values[parameter] = os.environ[variable]
    declared = {name.lower(): name for name in template_parameters(template)} | {k.lower(): k for k in values}
    for variable, value in os.environ.items():
        if variable.upper().startswith(PARAMETER_PREFIX) and len(variable) > len(PARAMETER_PREFIX):
            name = variable[len(PARAMETER_PREFIX) :]
            values[declared.get(name.lower(), name)] = value  # Windows upper-cases variable names
    values.update(store or {})
    result: list[dict[str, Any]] = []
    missing: list[str] = []
    for name, default in template_parameters(template).items():
        if name in values:
            result.append({"ParameterKey": name, "ParameterValue": values[name]})
        elif name in previous:
            result.append({"ParameterKey": name, "UsePreviousValue": True})
        elif default is None:
            missing.append(name)
    if missing:
        raise DeployError(f"{template.name}: no value for parameters {missing}")
    return result


SAM_BUCKET_VARIABLE = "SAM_ARTIFACT_BUCKET"
SAM_BUCKET_SSM_NAME = "/addons/org/sam-artifacts/bucket-name"


def sam_artifact_bucket() -> str:
    """Name of the add-ons SAM artifacts bucket, read from the environment variable the workflow sets.

    Fails closed: there is no fallback (the SAM managed stack is never read or created).
    """
    bucket = os.environ.get(SAM_BUCKET_VARIABLE, "").strip()
    if not bucket:
        raise DeployError(
            f"environment variable {SAM_BUCKET_VARIABLE} is not set: it holds the SAM artifacts bucket name, "
            f"read from the SSM parameter {SAM_BUCKET_SSM_NAME} (the deploy workflow sets it)"
        )
    return bucket


def sam_s3_prefix(env: str) -> str:
    """Prefix of this repository and environment inside the artifacts bucket: <repo-name>/<env>."""
    return f"{load_parameters(env)['Tags']['repo-name']}/{env}"


def stack_status(stack: str) -> str | None:
    completed = run(
        ["aws", "cloudformation", "describe-stacks", "--stack-name", stack, "--output", "json"], check=False
    )
    if completed.returncode != 0:
        if "does not exist" in completed.stderr:
            return None
        raise DeployError(f"cannot describe stack {stack}: {completed.stderr.strip()}")
    return str(json.loads(completed.stdout)["Stacks"][0]["StackStatus"])


def live_stack(env: str, unit: str) -> dict[str, Any] | None:
    """The deployed stack of a unit, or None when it holds no resources. A failed or running stack is an error:
    reading it as absent could take access away."""
    entry = next((e for e in [*load_stacks(env), *kept_stacks(env)] if e["unit"] == unit), None)
    if entry is None:
        return None
    command = ["aws", "cloudformation", "describe-stacks", "--stack-name", entry["stack"], "--output", "json"]
    completed = run(command, check=False)
    if completed.returncode != 0:
        if "does not exist" in completed.stderr:
            return None
        raise DeployError(f"cannot describe stack {entry['stack']}: {completed.stderr.strip()}")
    data: dict[str, Any] = json.loads(completed.stdout)["Stacks"][0]
    status = str(data["StackStatus"])
    if status in ABSENT_STATES:
        return None
    if not status.endswith("_COMPLETE"):
        raise DeployError(f"stack {entry['stack']} is in {status}: investigate it (read-only) before deploying again")
    return data


def live_parameters(data: dict[str, Any] | None) -> dict[str, str]:
    return {p["ParameterKey"]: p.get("ParameterValue", "") for p in (data or {}).get("Parameters", [])}


def postgres_removed(env: str) -> bool:
    """True when the live database stack was left without PostgreSQL by the removal run."""
    return live_parameters(live_stack(env, "database")).get("PostgresPresent") == "false"


def postgres_alive(env: str) -> bool:
    database = live_stack(env, "database")
    return database is not None and live_parameters(database).get("PostgresPresent", "true") == "true"


def store_parameters(env: str, declared: dict[str, str | None], store: str, dry_run: bool) -> dict[str, str]:
    """Values of the store parameters a template declares (dev only: prod keeps the template defaults).

    An ordinary deploy never removes: PostgresPresent is false only when the live database stack already is, or
    when there is none, and the history table stays granted while its stack exists."""
    values: dict[str, str] = {}
    if env != "dev":
        return values
    if "PostgresPresent" in declared:
        values["PostgresPresent"] = "true" if store == POSTGRES or postgres_alive(env) else "false"
    if "HistoryTablePresent" in declared:
        history = live_stack(env, "history")
        present = history is not None or store == DYNAMODB
        values["HistoryTablePresent"] = "true" if present else "false"
        if present and "HistoryKeyArn" in declared:
            outputs = {o["OutputKey"]: o["OutputValue"] for o in (history or {}).get("Outputs", [])}
            if "KeyArn" not in outputs and not dry_run:
                raise DeployError("the history stack has no output KeyArn: it must be deployed first")
            values["HistoryKeyArn"] = outputs.get("KeyArn", PLACEHOLDER_KEY_ARN)
    return values


def stack_outputs(stack: str) -> dict[str, str]:
    data = aws_json(["cloudformation", "describe-stacks", "--stack-name", stack])
    return {o["OutputKey"]: o["OutputValue"] for o in data["Stacks"][0].get("Outputs", [])}


def print_failed_events(stack: str) -> None:
    data = aws_json(
        ["cloudformation", "describe-stack-events", "--stack-name", stack, "--max-items", "40"], check=False
    )
    for event in (data or {}).get("StackEvents", []):
        if event.get("ResourceStatus", "").endswith("_FAILED"):
            line = f"  {event['LogicalResourceId']} {event['ResourceStatus']}: {event.get('ResourceStatusReason', '')}"
            print(redact(line))


def wait_stack(stack: str, expected: tuple[str, ...]) -> None:
    deadline = time.monotonic() + STACK_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        status = stack_status(stack)
        if status is None and "DELETE_COMPLETE" in expected:
            return
        if status and not status.endswith("_IN_PROGRESS"):
            if status in expected:
                return
            print_failed_events(stack)
            raise DeployError(f"stack {stack} ended in {status}")
        time.sleep(POLL_SECONDS)
    raise DeployError(f"timed out waiting for stack {stack}")


# ---------------------------------------------------------------------------
# Change set guard
# ---------------------------------------------------------------------------
def describe_change_set(stack: str, name: str) -> dict[str, Any]:
    changes: list[dict[str, Any]] = []
    token: str | None = None
    while True:
        args = ["cloudformation", "describe-change-set", "--stack-name", stack, "--change-set-name", name]
        if token:
            args += ["--next-token", token]
        page = aws_json(args)
        changes.extend(page.get("Changes", []))
        token = page.get("NextToken")
        if not token:
            page["Changes"] = changes
            result: dict[str, Any] = page
            return result


def wait_change_set(stack: str, name: str) -> dict[str, Any] | None:
    """Wait for the change set (bounded); None means it holds no changes."""
    deadline = time.monotonic() + CHANGE_SET_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        page = describe_change_set(stack, name)
        status = page.get("Status")
        if status == "CREATE_COMPLETE":
            return page
        if status == "FAILED":
            reason = page.get("StatusReason", "")
            if any(marker in reason for marker in NO_CHANGES):
                run(
                    [
                        "aws",
                        "cloudformation",
                        "delete-change-set",
                        "--stack-name",
                        stack,
                        "--change-set-name",
                        name,
                    ]
                )
                return None
            raise DeployError(f"change set of {stack} failed: {reason}")
        time.sleep(CHANGE_SET_POLL_SECONDS)
    raise DeployError(f"timed out waiting for the change set of {stack}")


# ---------------------------------------------------------------------------
# Deploy
# ---------------------------------------------------------------------------
def prepare_template(env: str, entry: dict[str, Any]) -> Path:
    """Template file to deploy: SAM templates are built and packaged (code to the SAM bucket)."""
    template: Path = REPO_ROOT / entry["template"]
    if not entry.get("sam"):
        return template
    unit = entry["unit"]
    build_dir = BUILD_DIR / "build" / unit
    packaged = BUILD_DIR / "packaged" / f"{unit}.yaml"
    packaged.parent.mkdir(parents=True, exist_ok=True)
    common = ["--config-env", env, "--config-file", str(AWS_DIR / "samconfig.toml")]
    storage = ["--s3-bucket", sam_artifact_bucket(), "--s3-prefix", sam_s3_prefix(env)]
    run(
        ["sam", "build", "--template-file", str(template), "--build-dir", str(build_dir), *common],
        timeout=BUILD_TIMEOUT_SECONDS,
    )
    run(
        [
            "sam",
            "package",
            "--template-file",
            str(build_dir / "template.yaml"),
            "--output-template-file",
            str(packaged),
            *common,
            *storage,
        ],
        timeout=BUILD_TIMEOUT_SECONDS,
    )
    return packaged


def change_set_name(run_id: str, attempt: str, unit: str) -> str:
    """Unique per run and attempt, so a re-run of the same run id never collides with a kept change set."""
    safe = re.sub(r"[^A-Za-z0-9-]", "-", f"iac-{run_id}-{attempt}-{unit}")
    return safe[:128]


def create_change_set(
    env: str,
    stack: str,
    name: str,
    change_set_type: str,
    template: Path,
    parameters: list[dict[str, Any]],
    tags: list[dict[str, str]],
    preflight: PreflightPass,
) -> None:
    """Create a change set. It needs the proof that the platform contract preflight passed for this environment:
    without it nothing is created (requirement 4.2: a missing platform parameter is reported by name, not by
    CloudFormation)."""
    if not isinstance(preflight, PreflightPass) or preflight.env != env:
        raise DeployError(
            f"refusing to create a change set for {stack}: there is no passing contract preflight for {env}"
        )
    with tempfile.TemporaryDirectory() as scratch:
        params_file = Path(scratch) / "parameters.json"
        tags_file = Path(scratch) / "tags.json"
        params_file.write_text(json.dumps(parameters), encoding="utf-8")
        tags_file.write_text(json.dumps(tags), encoding="utf-8")
        run(
            [
                "aws",
                "cloudformation",
                "create-change-set",
                "--stack-name",
                stack,
                "--change-set-name",
                name,
                "--change-set-type",
                change_set_type,
                "--template-body",
                f"file://{template}",
                "--parameters",
                f"file://{params_file}",
                "--tags",
                f"file://{tags_file}",
                "--capabilities",
                "CAPABILITY_IAM",
                "CAPABILITY_NAMED_IAM",
                "CAPABILITY_AUTO_EXPAND",
            ]
        )


def contract_check_change_set(page: dict[str, Any], env: str) -> None:
    """Stop on a removal, a replacement or a change caused by a platform contract value (whole, paginated result)."""
    parameters = load_parameters(env)["Parameters"]
    try:
        require_safe_change_set(page, contract_parameter_names({k: str(v) for k, v in parameters.items()}))
    except PreflightError as failure:
        for problem in failure.problems:
            print(f"::error::Contract check: {problem}")
        raise ContractRefused("the contract check refused the change set") from failure


def deploy_stack(
    env: str,
    entry: dict[str, Any],
    run_id: str,
    attempt: str,
    preflight: PreflightPass,
    *,
    dry_run: bool = False,
    store: str = POSTGRES,
) -> bool:
    """Deploy one stack; returns True when the stack existed (an update). With dry_run nothing is executed."""
    stack = entry["stack"]
    print(f"::group::{stack}")
    status = stack_status(stack)
    if status == "ROLLBACK_COMPLETE" and dry_run:
        raise DeployError(f"stack {stack} is in ROLLBACK_COMPLETE: the deployment would delete and create it again")
    if status == "ROLLBACK_COMPLETE":
        # A failed CREATE: the stack holds no resources and can only be deleted before it is created again.
        print(f"{stack} is in ROLLBACK_COMPLETE (a failed create). Events that failed first:")
        print_failed_events(stack)
        run(["aws", "cloudformation", "delete-stack", "--stack-name", stack])
        wait_stack(stack, ("DELETE_COMPLETE",))  # a DELETE_FAILED prints its failed events and stops
        print(f"{stack}: rolled-back stack deleted, creating it again")
        status = None
    if status in ("ROLLBACK_FAILED", "DELETE_FAILED", "UPDATE_ROLLBACK_FAILED") or (status or "").endswith(
        "_IN_PROGRESS"
    ):
        raise DeployError(f"stack {stack} is in {status}: investigate it (read-only) before deploying again")
    change_set_type = "CREATE" if status in (None, "REVIEW_IN_PROGRESS") else "UPDATE"
    existed = change_set_type == "UPDATE"
    template = prepare_template(env, entry)
    declared = template_parameters(REPO_ROOT / entry["template"])
    parameters = stack_parameters(env, REPO_ROOT / entry["template"], store_parameters(env, declared, store, dry_run))
    tags = [{"Key": k, "Value": v} for k, v in load_parameters(env)["Tags"].items()]
    name = change_set_name(run_id, attempt, entry["unit"])
    create_change_set(env, stack, name, change_set_type, template, parameters, tags, preflight)
    try:
        page = wait_change_set(stack, name)
    except DeployError:
        if dry_run:
            discard_dry_run_change_set(stack, name, existed)
        raise
    if page is None:
        print(f"{stack}: no changes")
    else:
        for change in page["Changes"]:
            d = change.get("ResourceChange", {})
            print(
                f"  {d.get('Action'):<7} {d.get('ResourceType'):<45} {d.get('LogicalResourceId')}"
                f" replacement={d.get('Replacement', '-')}"
            )
        try:
            contract_check_change_set(page, env)
        except ContractRefused as exc:
            if dry_run:
                discard_dry_run_change_set(stack, name, existed)
                raise ContractRefused(f"{stack}: {exc} (dry run; the change set was deleted)") from exc
            raise ContractRefused(f"{stack}: {exc}; the change set {name} was left for review") from exc
        if dry_run:
            discard_dry_run_change_set(stack, name, existed)
            print(f"{stack}: dry run, {len(page['Changes'])} changes pass the guard (nothing executed)")
            print("::endgroup::")
            return existed
        run(["aws", "cloudformation", "execute-change-set", "--stack-name", stack, "--change-set-name", name])
        wait_stack(stack, ("CREATE_COMPLETE", "UPDATE_COMPLETE"))
        print(f"{stack}: {change_set_type.lower()} complete")
    if dry_run:
        print("::endgroup::")
        return existed
    if env == "prod" or entry.get("terminationProtection"):
        run(
            [
                "aws",
                "cloudformation",
                "update-termination-protection",
                "--enable-termination-protection",
                "--stack-name",
                stack,
            ]
        )
    print("::endgroup::")
    return existed


def discard_dry_run_change_set(stack: str, name: str, existed: bool) -> None:
    """Remove what a dry run created: the change set, and the empty REVIEW_IN_PROGRESS stack of a new stack."""
    run(["aws", "cloudformation", "delete-change-set", "--stack-name", stack, "--change-set-name", name], check=False)
    if not existed and stack_status(stack) == "REVIEW_IN_PROGRESS":
        run(["aws", "cloudformation", "delete-stack", "--stack-name", stack], check=False)


def summary_lines(env: str, outputs: dict[str, dict[str, str]]) -> list[str]:
    """Markdown summary of a deployment: outputs per stack and what the owner does in shared-resources."""
    lines = [f"### Deployment of {env}", ""]
    for stack, values in outputs.items():
        lines.append(f"- `{stack}`")
        lines.extend(f"  - {key}: {value}" for key, value in sorted(values.items()))
    lines.extend(["", "What the owner does next:", f"- {SHARED_RESOURCES_LINE}"])
    return lines


def store_summary_lines(env: str, store: str, dry_run: bool) -> list[str]:
    alive = True
    if env == "dev" and store == DYNAMODB:
        alive = postgres_alive(env)
    elif env == "dev" and dry_run:
        alive = not postgres_removed(env)
    lines = [
        "",
        f"- Data store of this run: {store}",
        f"- PostgreSQL still alive: {'yes' if alive else 'no'}",
        "- The pods change only after `register-app`. The switch is done when the store test passes.",
    ]
    if dry_run and store == POSTGRES and not alive:
        lines.append("- Not evaluated: rotation and the 6 database and proxy alarms (PostgreSQL does not exist yet)")
    if dry_run and store == DYNAMODB and live_stack(env, "history") is None:
        lines.append("- Not evaluated: the 2 throttle alarms of the history table (it does not exist yet)")
    return lines


def run_preflight(env: str, github_environment: str, reader: ParameterReader | None = None) -> PreflightPass:
    """Read the platform contract and compare the environment tiers; the proof is needed to create a change set."""
    tier = read_parameter_file_tier(env, AWS_DIR / "parameters")
    try:
        proof = require_preflight(
            reader if reader is not None else boto3_reader(os.environ.get("AWS_REGION", "us-east-2")),
            env,
            github_environment,
            tier,
        )
    except PreflightError as failure:
        for problem in failure.problems:
            print(f"::error::{problem}")
        raise DeployError("the platform contract preflight failed: no change set was created") from failure
    except Exception as error:  # an SDK failure: only its code is printed, never the message (it can carry ARNs)
        code = getattr(error, "response", {}).get("Error", {}).get("Code", type(error).__name__)
        raise DeployError(f"the platform parameters could not be read ({code}): no change set was created") from error
    print(f"Platform contract {proof.contract_version} is complete for {env}")
    return proof


def is_missing_dependency(error: DeployError) -> bool:
    """True when the failure says that a parameter or export of a stack that does not exist yet is missing."""
    return any(marker in str(error) for marker in MISSING_DEPENDENCY_MARKERS)


def command_deploy(args: argparse.Namespace, reader: ParameterReader | None = None) -> int:
    if args.only and args.through:
        raise DeployError("use --through or --only, not both")
    config = load_parameters(args.env)  # fails before any change set when the file belongs to another environment
    store = data_store(args.env)
    preflight = run_preflight(args.env, args.github_environment, reader)
    run_id = os.environ.get("GITHUB_RUN_ID", str(int(time.time())))
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    outputs: dict[str, dict[str, str]] = {}
    pending_create = False  # dry run: an earlier stack does not exist, so later ones cannot be fully evaluated
    for entry in limit_stacks(deploy_entries(args.env, store), args.through, args.only):
        if store == DYNAMODB and entry["unit"] in POSTGRES_UNITS:
            print(f"{entry['stack']}: skipped (the data store is {DYNAMODB})")
            continue
        if store == POSTGRES and args.env == "dev":
            # Return to PostgreSQL after a removal run
            if entry["unit"] == "database" and not args.dry_run and postgres_removed(args.env):
                remove_proxy_log_group(config, args.env)  # RDS may have written it again: the name must be free
            if entry["unit"] == "rotation" and args.dry_run and postgres_removed(args.env):
                print(f"{entry['stack']}: not evaluated: PostgreSQL does not exist yet")
                continue
        if not unit_enabled(entry, config):
            print(f"{entry['stack']}: skipped ({entry['onlyIf']['parameter']} is not {entry['onlyIf']['equals']})")
            continue
        if args.dry_run:
            try:
                existed = deploy_stack(args.env, entry, run_id, attempt, preflight, dry_run=True, store=store)
            except DeployError as exc:
                if not pending_create or isinstance(exc, ContractRefused) or not is_missing_dependency(exc):
                    raise
                print(
                    f"::warning::{entry['stack']}: not evaluated in the dry run, it depends on a stack to create: "
                    f"{redact(str(exc))}"
                )
                continue
            pending_create = pending_create or not existed
            continue
        deploy_stack(args.env, entry, run_id, attempt, preflight, store=store)
        outputs[entry["stack"]] = stack_outputs(entry["stack"])
    if args.dry_run:
        print("Dry run finished: every evaluated change set passed the guard. Nothing was executed.")
        lines = [f"### Dry run of {args.env}", "", "Every evaluated change set passed the guard."]
        if not args.only:
            lines += store_summary_lines(args.env, store, True)
            print_redacted(lines)
        write_step_summary(lines)
        return 0
    summary = summary_lines(args.env, outputs)
    if not args.only:
        summary += store_summary_lines(args.env, store, False)
    print_redacted(summary)
    write_step_summary(summary)
    return 0


def print_redacted(lines: list[str]) -> None:
    """Print lines of state (stack outputs include role and secret ARNs) through the shared filter."""
    print(redact("\n".join(lines)))


def write_step_summary(lines: list[str]) -> None:
    """Append to the job summary, which the runner does not mask: account ids are redacted first."""
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as handle:
            handle.write(redact("\n".join(lines)) + "\n")


# ---------------------------------------------------------------------------
# Destroy (dev only)
# ---------------------------------------------------------------------------
def belongs_to_project(name: str, context: str) -> bool:
    """Names of this project's buckets and repositories carry <context>-eks (naming convention)."""
    return f"-{context}-eks-" in name


def read_unless_gone(args: list[str], gone: tuple[str, ...]) -> Any:
    """Run a read-only call: None when the resource is gone (one of the `gone` codes), an error for anything else.

    AccessDenied or throttling must never look like an empty bucket or repository: the teardown would report
    "nothing blocks" and fail later with a less direct cause.
    """
    completed = run(["aws", *args, "--output", "json"], check=False)
    if completed.returncode != 0:
        if any(code in completed.stderr for code in gone):
            return None
        raise DeployError(f"aws {' '.join(args[:2])} failed: {redact(completed.stderr.strip())[:300]}")
    return json.loads(completed.stdout) if completed.stdout.strip() else {}


def list_versions(bucket: str, limit: int) -> dict[str, Any] | None:
    page: dict[str, Any] | None = read_unless_gone(
        ["s3api", "list-object-versions", "--bucket", bucket, "--max-items", str(limit)], ("NoSuchBucket",)
    )
    return page


def list_images(repository: str, limit: int) -> dict[str, Any] | None:
    page: dict[str, Any] | None = read_unless_gone(
        ["ecr", "list-images", "--repository-name", repository, "--max-items", str(limit)],
        ("RepositoryNotFoundException",),
    )
    return page


def empty_bucket(bucket: str) -> int:
    """Delete every object version and delete marker of a versioned bucket (dev teardown only)."""
    removed = 0
    while True:
        page = list_versions(bucket, 1000)
        if page is None:
            return removed
        objects = [
            {"Key": item["Key"], "VersionId": item["VersionId"]}
            for kind in ("Versions", "DeleteMarkers")
            for item in page.get(kind) or []
        ]
        if not objects:
            return removed
        with tempfile.TemporaryDirectory() as scratch:
            batch = Path(scratch) / "delete.json"
            batch.write_text(json.dumps({"Objects": objects, "Quiet": True}), encoding="utf-8")
            result = aws_json(["s3api", "delete-objects", "--bucket", bucket, "--delete", f"file://{batch}"])
        # Quiet mode returns only failures: any entry stops the job instead of looping until the timeout.
        errors = (result or {}).get("Errors") or []
        if errors:
            sample = "; ".join(f"{e.get('Key')}: {e.get('Code')} {e.get('Message', '')}".strip() for e in errors[:5])
            raise DeployError(f"cannot empty bucket {bucket}: {len(errors)} objects not deleted ({sample})")
        removed += len(objects)


def stack_resources(stack: str) -> list[dict[str, Any]]:
    data = aws_json(["cloudformation", "list-stack-resources", "--stack-name", stack])
    return [r for r in data.get("StackResourceSummaries", []) if r.get("ResourceStatus") != "DELETE_COMPLETE"]


def processed_template(stack: str) -> dict[str, Any]:
    """Deployed template after the transforms (DeletionPolicy and EmptyOnDelete per logical ID); {} if unreadable."""
    data = aws_json(
        ["cloudformation", "get-template", "--stack-name", stack, "--template-stage", "Processed"],
        check=False,
    )
    body = (data or {}).get("TemplateBody")
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except ValueError:
            return {}
    return body if isinstance(body, dict) else {}


def termination_protection(stack: str) -> bool:
    data = aws_json(["cloudformation", "describe-stacks", "--stack-name", stack])
    return bool(data["Stacks"][0].get("EnableTerminationProtection"))


def bucket_has_objects(bucket: str) -> bool:
    page = list_versions(bucket, 1)
    return bool(page and (page.get("Versions") or page.get("DeleteMarkers")))


def repository_has_images(repository: str) -> bool:
    page = list_images(repository, 1)
    return bool(page and page.get("imageIds"))


def empty_on_delete(template: dict[str, Any], logical_id: str) -> bool:
    value = template.get("Resources", {}).get(logical_id, {}).get("Properties", {}).get("EmptyOnDelete")
    return value is True or str(value).lower() == "true"


def empty_repository(repository: str) -> int:
    """Delete every image of one repository (only when EmptyOnDelete is not set on it)."""
    removed = 0
    while True:
        page = list_images(repository, 100)
        ids = (page or {}).get("imageIds") or []
        if not ids:
            return removed
        with tempfile.TemporaryDirectory() as scratch:
            batch = Path(scratch) / "images.json"
            batch.write_text(json.dumps(ids), encoding="utf-8")
            run(
                [
                    "aws",
                    "ecr",
                    "batch-delete-image",
                    "--repository-name",
                    repository,
                    "--image-ids",
                    f"file://{batch}",
                ]
            )
        removed += len(ids)


def plan_stack(entry: dict[str, Any], status: str) -> list[str]:
    """Markdown lines: status, resources, what would be retained and what blocks a delete."""
    stack = entry["stack"]
    resources = stack_resources(stack)
    template = processed_template(stack)
    definitions = template.get("Resources", {})
    lines = [f"- `{stack}` ({status}): {len(resources)} resources"]
    lines.extend(f"  - {r['ResourceType']} {r['LogicalResourceId']}" for r in resources)
    retained = [
        f"{r['LogicalResourceId']} ({definitions.get(r['LogicalResourceId'], {}).get('DeletionPolicy')})"
        for r in resources
        if definitions.get(r["LogicalResourceId"], {}).get("DeletionPolicy")
        in ("Retain", "RetainExceptOnCreate", "Snapshot")
    ]
    if template:
        lines.append(f"  - Retained on delete: {', '.join(retained) if retained else 'nothing'}")
    else:
        lines.append("  - Retained on delete: unknown (processed template not readable)")
    blockers: list[str] = []
    if termination_protection(stack):
        blockers.append("termination protection (turned off by destroy, dev only)")
    for r in resources:
        physical = r.get("PhysicalResourceId", "")
        if r["ResourceType"] == "AWS::S3::Bucket" and physical and bucket_has_objects(physical):
            blockers.append(f"bucket {physical} is not empty (emptied by destroy, all versions)")
        if r["ResourceType"] == "AWS::ECR::Repository" and physical and repository_has_images(physical):
            how = "EmptyOnDelete" if empty_on_delete(template, r["LogicalResourceId"]) else "emptied by destroy"
            blockers.append(f"repository {physical} holds images ({how})")
    lines.append(f"  - Blocks a delete: {'; '.join(blockers) if blockers else 'nothing'}")
    return lines


Present = dict[str, tuple[dict[str, Any], str]]
WAIT_GONE_TIMEOUT_SECONDS = 20 * 60
BACKEND_REGISTRY = "backend_registry.py"


def run_script(name: str, *arguments: str) -> int:
    """Run a script of scripts/ with this interpreter and return its exit code (its output goes to the log)."""
    script = REPO_ROOT / "scripts" / name
    try:
        completed = subprocess.run(  # noqa: S603
            [sys.executable, str(script), *arguments],
            check=False,
            timeout=WAIT_GONE_TIMEOUT_SECONDS + COMMAND_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as error:
        raise DeployError(f"{name} timed out") from error
    return completed.returncode


def wait_application_gone(env: str, config: dict[str, Any]) -> None:
    """Wait until no load balancer and no target group of this application exists (requirement 8.3).

    The application was disabled before (the destroy workflow commits `enabled: false` to its release record), so
    Argo CD prunes the Ingress and the platform controller deletes the load balancer. The network stack cannot be
    deleted while they exist.
    """
    repo_name = config["Tags"]["repo-name"]
    code = run_script(
        BACKEND_REGISTRY,
        "wait-gone",
        "--env",
        env,
        "--repo-name",
        repo_name,
        "--timeout",
        str(WAIT_GONE_TIMEOUT_SECONDS),
    )
    if code != 0:
        raise DeployError(
            "the load balancer or the target groups of the application are still there (or could not be read): "
            "check that the application was disabled in the configuration repository, then run the destroy again. "
            "No stack was deleted."
        )


def remove_registration(context: str, env: str) -> None:
    """Remove the API backend parameters of the shared edge (scripts/backend_registry.py; absent ones are fine)."""
    code = run_script(BACKEND_REGISTRY, "deregister", "--env", env, "--context", context)
    if code != 0:
        raise DeployError("cannot remove the API backend registration")


def destroy_plan_lines(config: dict[str, Any], env: str) -> list[str]:
    """What the destroy does around the stacks (read-only)."""
    return [
        "#### Around the stacks",
        "- Before this command: the application is disabled in the configuration repository (`enabled: false`), so "
        "Argo CD prunes it and the platform controller removes its load balancer",
        f"- Wait until no load balancer and no target group tagged repo-name={config['Tags']['repo-name']} is left "
        f"(at most {WAIT_GONE_TIMEOUT_SECONDS // 60} minutes)",
        f"- SSM parameters removed: the dns-name and hosted-zone-id of the API backend registration of {env}",
        "- Only the stacks of aws/templates/stacks.json are touched; the platform, its cluster, network, Argo CD "
        "and every other application stay as they are",
        "- Kept on purpose: history (table and its key), when the data store was ever DynamoDB",
    ]


def proxy_log_group_name(config: dict[str, Any], env: str) -> str:
    """Log group that RDS Proxy creates for the proxy of this project and environment (exact name)."""
    p = config["Parameters"]
    return f"/aws/rds/proxy/rdsp-{p['RegionCode']}-{p['Context']}-eks-{env}"


def remove_proxy_log_group(config: dict[str, Any], env: str) -> None:
    """Delete the RDS Proxy log group when it survived the stacks. Exact name only, never a prefix match."""
    name = proxy_log_group_name(config, env)
    found = aws_json(["logs", "describe-log-groups", "--log-group-name-prefix", name], check=False) or {}
    if not any(group.get("logGroupName") == name for group in found.get("logGroups", [])):
        print(f"Log group {name}: not present, nothing to delete")
        return
    run(["aws", "logs", "delete-log-group", "--log-group-name", name])
    print(f"Log group {name}: deleted (residue of the RDS proxy that CloudFormation did not own)")


def destroy_stack(entry: dict[str, Any], context: str) -> None:
    stack = entry["stack"]
    print(f"::group::Delete {stack}")
    if termination_protection(stack):
        run(
            [
                "aws",
                "cloudformation",
                "update-termination-protection",
                "--no-enable-termination-protection",
                "--stack-name",
                stack,
            ]
        )
        print("Termination protection turned off (dev)")
    resources = stack_resources(stack)
    template = processed_template(stack)
    for r in resources:
        physical = r.get("PhysicalResourceId", "")
        if not physical or r["ResourceType"] not in ("AWS::S3::Bucket", "AWS::ECR::Repository"):
            continue
        # Only the buckets and repositories of THIS stack (list-stack-resources) and of this project's naming.
        if not belongs_to_project(physical, context):
            raise DeployError(f"{physical} in {stack} does not carry '-{context}-eks-' in its name: not emptied")
        if r["ResourceType"] == "AWS::S3::Bucket":
            print(f"Emptied {physical}: {empty_bucket(physical)} object versions and delete markers removed")
        elif not empty_on_delete(template, r["LogicalResourceId"]):
            print(f"Emptied {physical}: {empty_repository(physical)} images removed")
    run(["aws", "cloudformation", "delete-stack", "--stack-name", stack])
    wait_stack(stack, ("DELETE_COMPLETE",))
    print(f"{stack}: deleted")
    print("::endgroup::")


def command_destroy(args: argparse.Namespace) -> int:
    if args.env != "dev":
        raise DeployError("destroy is only supported for dev")
    config = load_parameters(args.env)  # EnvType of the parameter file must be the environment being destroyed
    entries = load_stacks(args.env)  # the stacks of this repository only: the platform stacks are not in the file
    present = [(entry, stack_status(entry["stack"])) for entry in reversed(entries)]
    present = [(entry, status) for entry, status in present if status is not None]
    summary = [
        "### Destroy DEV (calculator) with CloudFormation",
        "",
        f"Stacks present (reverse deploy order): {len(present)}",
        "",
    ]
    for entry, status in present:
        summary.extend(plan_stack(entry, status or ""))
    if not present:
        summary.append("Nothing is deployed: nothing to destroy.")
    summary.extend(["", *destroy_plan_lines(config, args.env)])
    print("\n".join(summary))
    write_step_summary(summary)
    if args.mode != "destroy":
        print("Nothing was deleted (mode plan).")
        return 0
    wait_application_gone(args.env, config)  # first: the controller still runs and removes what is left
    remove_registration(config["Parameters"]["Context"], args.env)  # after the load balancer is gone
    for entry, _ in present:
        destroy_stack(entry, config["Parameters"]["Context"])
    remove_proxy_log_group(config, args.env)  # safeguard: only after every stack of this repository is gone
    return 0


# ---------------------------------------------------------------------------
# Removal of PostgreSQL (dev on DynamoDB)
# ---------------------------------------------------------------------------
# Stage -> change sets, in order; POSTGRES_UNITS are deleted after "consumers". Two stages: a session lasts one hour
REMOVAL_STAGES = {"consumers": ("alarms", "identity", "storage"), "database": ("database",)}
CONNECTION_MINUTES, CONNECTION_POINTS = 15, 10
SURVIVOR_ATTEMPTS, SURVIVOR_WAIT_SECONDS = 20, 30  # a secret deleted without recovery takes minutes to disappear
GONE = ("NotFound", "NoSuchEntity")
# What the removal must not leave: read call and fixed name (<b> is <region>-<context>-eks)
POSTGRES_RESOURCES = (
    ("rds describe-db-instances --db-instance-identifier", "rds-<b>-"),
    ("rds describe-db-proxies --db-proxy-name", "rdsp-<b>-"),
    ("secretsmanager describe-secret --secret-id", "sm-<b>-app-"),
    ("lambda get-function --function-name", "fnc-<b>-db-rotation-"),
    ("iam get-role --role-name", "iamr-<b>-migrate-"),
    ("rds describe-db-subnet-groups --db-subnet-group-name", "dbsg-<b>-"),
    ("rds describe-db-parameter-groups --db-parameter-group-name", "dbpg-<b>-"),
)


def postgres_names(config: dict[str, Any], env: str) -> list[list[str]]:
    base = f"{config['Parameters']['RegionCode']}-{config['Parameters']['Context']}-eks"
    return [[*call.split(), name.replace("<b>", base) + env] for call, name in POSTGRES_RESOURCES]


def proxy_connections(config: dict[str, Any], env: str) -> list[float] | None:
    """Client connections of the proxy, one maximum per minute. None (nothing to wait for) when there is no proxy or
    it answers that it has no target; a proxy without targets may publish no metric at all."""
    call = postgres_names(config, env)[1]
    missing = ("DBProxyNotFoundFault",)  # only this code: every other error stops the run
    if read_unless_gone(call, missing) is None:
        return None
    targets = read_unless_gone(["rds", "describe-db-proxy-targets", "--db-proxy-name", call[-1]], missing)
    if targets is None or targets.get("Targets") == []:
        return None
    end = datetime.now(UTC)
    data = aws_json(
        ["cloudwatch", "get-metric-statistics", "--namespace", "AWS/RDS", "--metric-name", "ClientConnections"]
        + ["--dimensions", f"Name=ProxyName,Value={call[-1]}", "--period", "60", "--statistics", "Maximum"]
        + ["--start-time", (end - timedelta(minutes=CONNECTION_MINUTES)).isoformat(), "--end-time", end.isoformat()]
    )
    return [float(point["Maximum"]) for point in data.get("Datapoints", [])]


def check_removal(page: dict[str, Any], env: str, unit: str) -> None:
    """Only the listed removals and modifications; what remains still passes the guard of every deployment."""
    lists, kept = json.loads(STACKS_FILE.read_text(encoding="utf-8"))["postgresOnly"], []
    for change in page["Changes"]:
        detail = change.get("ResourceChange", {})
        action, name = detail.get("Action"), detail.get("LogicalResourceId")
        if action == "Modify" and name in lists["modify"][unit]:
            kept.append(change)
        elif not (action == "Remove" and name in lists["remove"][unit]):
            raise ContractRefused(f"{unit}: {action} of {name} is not in the removal list; nothing was executed")
    contract_check_change_set({**page, "Changes": kept}, env)


def remove_from_stack(env: str, unit: str, preflight: PreflightPass) -> None:
    entry, data = find_entry(env, unit), live_stack(env, unit)
    stack = entry["stack"]
    if data is None:
        print(f"{stack}: not deployed, nothing to remove")
        return
    template = REPO_ROOT / entry["template"]
    store = store_parameters(env, template_parameters(template), DYNAMODB, False) | {"PostgresPresent": "false"}
    parameters = stack_parameters(env, template, store, previous=tuple(live_parameters(data)))  # live ALB dimensions
    tags = [{"Key": k, "Value": v} for k, v in load_parameters(env)["Tags"].items()]
    run_id = os.environ.get("GITHUB_RUN_ID", str(int(time.time())))
    name = change_set_name(run_id, os.environ.get("GITHUB_RUN_ATTEMPT", "1"), f"remove-{unit}")
    create_change_set(env, stack, name, "UPDATE", template, parameters, tags, preflight)
    page = wait_change_set(stack, name)
    if page is None:
        print(f"{stack}: no changes (already done)")
        return
    for change in page["Changes"]:
        d = change.get("ResourceChange", {})
        print(f"  {d.get('Action'):<7} {d.get('ResourceType'):<45} {d.get('LogicalResourceId')}")
    check_removal(page, env, unit)
    run(["aws", "cloudformation", "execute-change-set", "--stack-name", stack, "--change-set-name", name])
    wait_stack(stack, ("UPDATE_COMPLETE",))
    print(f"{stack}: update complete")


def check_survivors(config: dict[str, Any], env: str) -> None:
    """By name: CloudFormation can forget a resource it could not delete and still end in UPDATE_COMPLETE."""
    log_group = proxy_log_group_name(config, env)
    for attempt in range(1, SURVIVOR_ATTEMPTS + 1):
        left = [call[-1] for call in postgres_names(config, env) if read_unless_gone(call, GONE) is not None]
        found = aws_json(["logs", "describe-log-groups", "--log-group-name-prefix", log_group])
        if any(group.get("logGroupName") == log_group for group in found.get("logGroups", [])):
            left.append(f"log group {log_group}")
        if not left:
            print("Nothing of PostgreSQL is left")
            return
        if attempt < SURVIVOR_ATTEMPTS:
            time.sleep(SURVIVOR_WAIT_SECONDS)
    raise DeployError(f"still there after the removal (delete by hand, owner's go-ahead): {'; '.join(left)}")


def removal_plan_lines(env: str, points: list[float] | None) -> list[str]:
    lists = json.loads(STACKS_FILE.read_text(encoding="utf-8"))["postgresOnly"]
    lines = ["### Removal of PostgreSQL (data store DynamoDB)", ""]
    for unit in (*REMOVAL_STAGES["consumers"], *POSTGRES_UNITS, *REMOVAL_STAGES["database"]):
        stack = find_entry(env, unit)["stack"]
        if unit in POSTGRES_UNITS:  # deleted whole, also after a failed delete: the same check as the destroy
            text = "not deployed" if stack_status(stack) is None else "the whole stack is deleted"
        elif live_stack(env, unit) is None:
            text = "not deployed"
        else:
            present = {r["LogicalResourceId"] for r in stack_resources(stack)}
            remove = [name for name in lists["remove"][unit] if name in present]
            text = f"removes {', '.join(remove) or 'nothing'}; modifies {', '.join(lists['modify'][unit]) or 'nothing'}"
        lines.append(f"- `{stack}`: {text}")
    found = (
        "no proxy with a target" if points is None else f"maximum {max(points, default=0):.0f} in {len(points)} points"
    )
    lines.append(f"- Client connections of the proxy, last {CONNECTION_MINUTES} minutes: {found}")
    return [*lines, "- No snapshot: the PostgreSQL history is lost. Kept: the cursor secret and the history table"]


def command_remove_postgres(args: argparse.Namespace) -> int:
    config = load_parameters(args.env)
    if data_store(args.env) != DYNAMODB:
        raise DeployError(f"refused: the removal needs DATA_STORE {DYNAMODB}")
    if live_parameters(live_stack(args.env, "identity")).get("HistoryTablePresent") != "true":
        raise DeployError("refused: the last deployment did not give the pods access to the history table")
    points = proxy_connections(config, args.env)
    if args.mode != "destroy":
        lines = removal_plan_lines(args.env, points)
        print("\n".join(lines))
        write_step_summary(lines)
        print("Nothing was deleted (mode plan).")
        return 0
    if args.store_test_passed != "true":
        raise DeployError("refused: confirm that the store test passed (input store_test_passed)")
    # The gate belongs to the first stage; without a proxy a rerun goes on to what is left
    if args.stage != "database" and points is not None and (len(points) < CONNECTION_POINTS or max(points) > 0):
        found = f"maximum {max(points, default=0):.0f}, {len(points)} of {CONNECTION_POINTS} data points"
        raise DeployError(f"refused: the proxy has clients or too little data ({found})")
    preflight = run_preflight(args.env, args.env)
    for stage, units in REMOVAL_STAGES.items():
        if args.stage not in ("all", stage):
            continue
        for unit in units:
            remove_from_stack(args.env, unit, preflight)
        if stage == "consumers":
            for unit in POSTGRES_UNITS:
                entry = find_entry(args.env, unit)
                if stack_status(entry["stack"]) is not None:  # DELETE_FAILED is deleted again, as in the destroy
                    destroy_stack(entry, config["Parameters"]["Context"])
        else:
            remove_proxy_log_group(config, args.env)
            check_survivors(config, args.env)
    return 0


# ---------------------------------------------------------------------------
# Read-only helpers
# ---------------------------------------------------------------------------
def find_entry(env: str, unit: str) -> dict[str, Any]:
    for entry in load_stacks(env):
        if entry["unit"] == unit:
            return entry
    raise DeployError(f"unknown unit {unit}")


def command_output(args: argparse.Namespace) -> int:
    """Print one stack output as it is: NOT redacted on purpose.

    The workflows capture the value with command substitution and use it (registry login, queue URL), so a redacted
    value would break them; every caller runs `::add-mask::` on the captured value before using it.
    """
    print(stack_outputs(find_entry(args.env, args.unit)["stack"])[args.key])
    return 0


def command_params(args: argparse.Namespace) -> int:
    entry = find_entry(args.env, args.unit)
    lines = [
        f"{item['ParameterKey']}={'***' if item['ParameterKey'] in HIDDEN_PARAMETERS else item['ParameterValue']}"
        for item in stack_parameters(args.env, REPO_ROOT / entry["template"])
    ]
    print_redacted(lines)
    return 0


def command_remove_proxy_log_group(args: argparse.Namespace) -> int:
    """For the Terraform destroy, after its units: the same safeguard as at the end of the CloudFormation destroy."""
    remove_proxy_log_group(load_parameters(args.env), args.env)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    deploy = sub.add_parser("deploy")
    deploy.add_argument("--env", required=True, choices=["dev", "prod"])
    deploy.add_argument(
        "--github-environment",
        required=True,
        metavar="NAME",
        help="name of the GitHub environment of the job; the preflight compares it with the platform tier",
    )
    deploy.add_argument(
        "--through",
        metavar="UNIT",
        default=None,
        help="deploy the units of stacks.json in order up to and including UNIT (default: all)",
    )
    deploy.add_argument(
        "--only",
        metavar="UNIT",
        default=None,
        help="deploy only this unit of stacks.json (not together with --through)",
    )
    deploy.add_argument(
        "--dry-run",
        action="store_true",
        help="create and check the change sets with the guard but never execute them (they are deleted afterwards)",
    )
    deploy.set_defaults(handler=command_deploy)
    destroy = sub.add_parser("destroy")
    destroy.add_argument("--env", required=True, choices=["dev"])
    destroy.add_argument("--mode", required=True, choices=["plan", "destroy"])
    destroy.set_defaults(handler=command_destroy)
    removal = sub.add_parser("remove-postgres")
    removal.add_argument("--env", required=True, choices=["dev"])
    removal.add_argument("--mode", required=True, choices=["plan", "destroy"])
    removal.add_argument("--stage", choices=["all", *REMOVAL_STAGES], default="all")
    removal.add_argument("--store-test-passed", choices=["true", "false"], default="false")
    removal.set_defaults(handler=command_remove_postgres)
    log_group = sub.add_parser("remove-proxy-log-group")
    log_group.add_argument("--env", required=True, choices=["dev"])
    log_group.set_defaults(handler=command_remove_proxy_log_group)
    output = sub.add_parser("output")
    output.add_argument("--env", required=True, choices=["dev", "prod"])
    output.add_argument("--unit", required=True)
    output.add_argument("--key", required=True)
    output.set_defaults(handler=command_output)
    params = sub.add_parser("params")
    params.add_argument("--env", required=True, choices=["dev", "prod"])
    params.add_argument("--unit", required=True)
    params.set_defaults(handler=command_params)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.handler(args))
    except DeployError as exc:
        print(f"::error::{redact(str(exc))}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
