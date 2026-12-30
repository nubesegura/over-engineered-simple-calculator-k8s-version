"""The Terraform path of the pipeline (spec 004, milestone 3): plan check, units action and workflow steps.

The shell of the action and of the steps runs with stub `aws`, `terragrunt` and `sleep` commands: nothing reaches AWS.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import BASH, REPO, needs_bash

pytestmark = needs_bash
ACTION = REPO / ".github" / "actions" / "tf-units"
UNITS = REPO / "aws" / "terraform" / "environments" / "dev"


def workflow(name: str) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((REPO / ".github" / "workflows" / name).read_text(encoding="utf-8"))
    return data


def step(name: str, job: str, step_name: str) -> dict[str, Any]:
    found: list[dict[str, Any]] = [s for s in workflow(name)["jobs"][job]["steps"] if s.get("name") == step_name]
    return found[0]


def plan(*changes: tuple[str, list[str]]) -> str:
    resources = [{"address": f"{t}.x", "type": t, "change": {"actions": a}} for t, a in changes]
    return json.dumps({"format_version": "1.2", "resource_changes": resources})


def shell(script: str, tmp: Path, stubs: dict[str, str], **env: str) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in stubs.items():
        (bin_dir / name).write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    environment = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp),
        "GITHUB_STEP_SUMMARY": str(tmp / "summary"),
        "CALLS": str(tmp / "calls"),
        **env,
    }
    return subprocess.run(  # noqa: S603
        [str(BASH), "-c", script], cwd=REPO, env=environment, capture_output=True, text=True, check=False, timeout=60
    )


# --------------------------------------------------------------------------- plan check
def check(document: str, *, destroy: bool = False, allow: str = "", tmp: Path) -> subprocess.CompletedProcess[str]:
    (tmp / "allow").write_text(allow, encoding="utf-8")
    command = ["jq", "-r", "--arg", "unit", "database", "--argjson", "destroy", json.dumps(destroy)]
    command += ["--rawfile", "allow", str(tmp / "allow"), "-f", str(ACTION / "check.jq")]
    return subprocess.run(command, input=document, capture_output=True, text=True, check=False, timeout=60)  # noqa: S603


@pytest.mark.parametrize(
    ("actions", "blocked"),
    [
        (["create"], False),
        (["update"], False),
        (["delete"], True),
        (["delete", "create"], True),
        (["create", "delete"], True),
        (["forget"], True),
    ],
)
def test_a_deployment_never_deletes_replaces_or_forgets(tmp_path: Path, actions: list[str], blocked: bool) -> None:
    out = check(plan(("aws_sqs_queue", actions)), tmp=tmp_path).stdout
    assert out.startswith("BLOCKED ") is blocked and "aws_sqs_queue.x" in out


def test_an_exception_is_by_unit_kind_and_address_and_never_for_data(tmp_path: Path) -> None:
    allow = "# owner\ndatabase replace aws_sqs_queue.x\ndatabase replace aws_db_instance.x\n"
    document = plan(("aws_sqs_queue", ["delete", "create"]), ("aws_db_instance", ["delete", "create"]))
    lines = check(document, allow=allow, tmp=tmp_path).stdout.splitlines()
    assert [line.startswith("BLOCKED ") for line in lines] == [False, True]
    other = check(plan(("aws_sqs_queue", ["delete"])), allow=allow, tmp=tmp_path).stdout
    assert other.startswith("BLOCKED ")  # the entry names a replacement
    assert check(plan(), allow="replace everything\n", tmp=tmp_path).returncode != 0
    real = (ACTION / "allowed-changes.txt").read_text(encoding="utf-8")
    assert all(line.startswith("#") for line in real.splitlines())


def test_a_destroy_plan_may_only_delete(tmp_path: Path) -> None:
    document = plan(("aws_kms_key", ["delete"]), ("aws_sqs_queue", ["create"]))
    lines = check(document, destroy=True, tmp=tmp_path).stdout.splitlines()
    assert [line.startswith("BLOCKED ") for line in lines] == [False, True]
    assert check("{}", tmp=tmp_path).returncode != 0


# --------------------------------------------------------------------------- units action
AWS_STUB = """echo "aws $1 $2" >> "$CALLS"
if [ "$1 $2" = "ssm get-parameter" ]; then echo "${BUCKET-mock-bucket}"; fi
if [ "$1" = "dynamodb" ]; then echo "$TABLE_ANSWER" >&2; [ -z "$KEY" ] && exit 254; echo "$KEY"; fi"""
TERRAGRUNT_STUB = """shift 2; shift
echo "tg $* mocks=$TG_ALLOW_MOCKS destroy=$TG_DESTROY" >> "$CALLS"
[ "$1" != "plan" ] || echo "table=${HISTORY_TABLE_NAME-} key=${HISTORY_KEY_ARN:+set}" >> "$CALLS"
case "$1" in
  show) cat "$PLAN" ;;
  output) echo '{}' ;;
esac"""


def units(tmp: Path, mode: str, document: str, **env: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    script = yaml.safe_load((ACTION / "action.yml").read_text(encoding="utf-8"))["runs"]["steps"][0]["run"]
    (tmp / "plan.json").write_text(document, encoding="utf-8")
    (tmp / "package.zip").write_bytes(b"zip")
    result = shell(
        script,
        tmp,
        {"aws": AWS_STUB, "terragrunt": TERRAGRUNT_STUB},
        UNITS=env.pop("UNITS", "rotation"),
        MODE=mode,
        CHECK=str(ACTION / "check.jq"),
        ALLOWED=str(ACTION / "allowed-changes.txt"),
        PLAN=str(tmp / "plan.json"),
        TG_ROTATION_ZIP=str(tmp / "package.zip"),
        TG_DESTROY="true",  # an ambient value never reaches a deployment
        **env,
    )
    calls = tmp / "calls"
    return result, calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []


def test_a_deployment_uploads_the_package_and_applies_exactly_the_saved_plan(tmp_path: Path) -> None:
    result, calls = units(tmp_path, "deploy", plan(("aws_lambda_function", ["create"])))
    assert result.returncode == 0, result.stderr
    saved = str(tmp_path / "tf" / "rotation.tfplan")
    applies = [c for c in calls if c.startswith("tg apply")]
    assert applies == [f"tg apply -input=false -no-color {saved} mocks=false destroy=false"]
    assert f"tg plan -input=false -no-color -out={saved} mocks=false destroy=false" in calls
    assert calls.index("aws s3 cp") < calls.index(applies[0])
    assert (tmp_path / "tf" / "outputs" / "rotation.json").is_file()


@pytest.mark.parametrize("mode", ["review-only", "destroy-plan"])
def test_a_plan_with_placeholders_is_never_applied_or_kept(tmp_path: Path, mode: str) -> None:
    result, calls = units(tmp_path, mode, plan())
    assert result.returncode == 0, result.stderr
    assert not [c for c in calls if c.startswith(("tg apply", "aws s3"))]
    assert any("mocks=true" in c for c in calls) and not list((tmp_path / "tf").glob("*.tfplan*"))


def test_a_destroy_applies_the_saved_destroy_plan_only_when_it_deletes(tmp_path: Path) -> None:
    result, calls = units(tmp_path, "destroy", plan(("aws_sqs_queue", ["delete"])))
    assert result.returncode == 0, result.stderr
    assert [c for c in calls if c.startswith("tg plan")][0].startswith("tg plan -input=false -no-color -destroy ")
    assert [c for c in calls if c.startswith("tg apply")][0].endswith("mocks=true destroy=true")
    (tmp_path / "calls").unlink()
    _, calls = units(tmp_path, "destroy", plan())
    assert not [c for c in calls if c.startswith("tg apply")]


def test_a_blocked_plan_an_unknown_mode_and_a_missing_bucket_stop_the_run(tmp_path: Path) -> None:
    result, calls = units(tmp_path, "deploy", plan(("aws_sqs_queue", ["delete"])), UNITS="storage alarms")
    assert result.returncode == 1 and "BLOCKED delete aws_sqs_queue.x" in result.stdout
    assert (
        not [c for c in calls if c.startswith("tg apply")] and len([c for c in calls if c.startswith("tg plan")]) == 1
    )
    assert units(tmp_path, "apply-all", plan())[0].returncode == 1
    result, _ = units(tmp_path, "deploy", plan(), BUCKET="")
    assert result.returncode == 1 and "account baseline" in result.stderr


@pytest.mark.parametrize(
    ("key", "answer", "code", "seen"),
    [
        ("arn:aws:kms:r:111122223333:key/k", "", 0, "table=tb-useast2-oecalc-eks-history-dev key=set"),
        ("", "ResourceNotFoundException", 0, "table= key="),
        ("", "AccessDeniedException", 1, None),
    ],
)
def test_the_history_table_is_looked_up_before_its_plan(
    tmp_path: Path, key: str, answer: str, code: int, seen: str | None
) -> None:
    result, calls = units(tmp_path, "deploy", plan(), UNITS="history", KEY=key, TABLE_ANSWER=answer)
    assert result.returncode == code, result.stderr
    assert [c for c in calls if c.startswith("table=")] == ([seen] if seen else [])


def test_an_import_is_shown_and_the_history_table_is_never_removed(tmp_path: Path) -> None:
    change = {"actions": ["no-op"], "importing": {"id": "secret-id"}}
    resource = {"address": "a.b", "type": "aws_dynamodb_table", "change": change}
    document = json.dumps({"format_version": "1.2", "resource_changes": [resource]})
    assert check(document, tmp=tmp_path).stdout == "no-op+import a.b aws_dynamodb_table\n"
    allow = "database delete aws_dynamodb_table.x\n"
    for destroy in (False, True):
        out = check(plan(("aws_dynamodb_table", ["delete"])), destroy=destroy, allow=allow, tmp=tmp_path).stdout
        assert out.startswith("BLOCKED ")
    keys = [{"server_side_encryption": [{"kms_key_arn": arn}]} for arn in ("a", "b")]
    resource["change"] = {"actions": ["update"], "before": keys[0], "after": keys[1]}
    rekey = json.dumps({"format_version": "1.2", "resource_changes": [resource]})
    assert check(rekey, tmp=tmp_path).stdout.startswith("BLOCKED ")


def test_placeholders_of_a_destroy_are_set_by_the_action_only() -> None:
    for name in ("rotation", "alarms"):
        body = (UNITS.parent / "common" / f"{name}.hcl").read_text(encoding="utf-8")
        assert 'get_env("TG_DESTROY", "false") == "true"' in body
        assert '(get_env("TG_ALLOW_MOCKS", "false") == "true" && get_terraform_command() == "plan")' in body
    # Mock outputs never reach an apply.
    switch = 'get_env("TG_ALLOW_MOCKS", "false") == "true"'
    line = f'mock_commands = {switch} ? ["init", "validate", "plan", "show"] : ["init", "validate"]'
    for unit in (UNITS.parent / "common").glob("*.hcl"):
        body = unit.read_text(encoding="utf-8")
        assert "mock_outputs_allowed_terraform_commands" not in body or line in body, unit.name
    workflows = "".join(p.read_text(encoding="utf-8") for p in (REPO / ".github" / "workflows").glob("*.yml"))
    assert "TG_DESTROY:" not in workflows and "TG_ALLOW_MOCKS" not in workflows


# --------------------------------------------------------------------------- workflows
@pytest.mark.parametrize(
    ("tool", "target", "ref", "code"),
    [
        ("cloudformation", "dev", "refs/heads/develop", 0),
        ("cloudformation", "prod", "refs/heads/main", 0),
        ("terraform", "dev", "refs/heads/develop", 0),
        ("terraform", "prod", "refs/heads/main", 1),
        ("pulumi", "dev", "refs/heads/develop", 1),
    ],
)
def test_the_first_step_accepts_the_tool_per_environment(
    tmp_path: Path, tool: str, target: str, ref: str, code: int
) -> None:
    first = workflow("deploy.yml")["jobs"]["deploy"]["steps"][0]
    result = shell(first["run"], tmp_path, {}, IAC_TOOL=tool, TARGET=target, REF=ref)
    assert result.returncode == code and "pulumi" not in result.stdout


@pytest.mark.parametrize(("state", "code"), [("AVAILABLE\tNone", 0), ("UNAVAILABLE\tAUTH_FAILURE", 1)])
def test_the_job_fails_while_the_proxy_target_is_not_available(tmp_path: Path, state: str, code: int) -> None:
    (tmp_path / "tf" / "outputs").mkdir(parents=True)
    (tmp_path / "tf" / "outputs" / "proxytarget.json").write_text('{"proxy_name": {"value": "p"}}', encoding="utf-8")
    script = step("deploy.yml", "status-calculator", "Terraform: wait for the proxy target")["run"]
    result = shell(script, tmp_path, {"aws": f"printf '{state}\\n'", "sleep": ":"})
    assert result.returncode == code, result.stdout + result.stderr
    assert ("AUTH_FAILURE" in result.stdout) is (code == 1)


def test_the_units_of_both_workflows_are_the_nine_units_in_dependency_order() -> None:
    deploy, destroy = workflow("deploy.yml")["env"], workflow("destroy.yml")["env"]
    keys = ("TF_SECURITY_UNITS", "TF_APP_UNITS", "TF_PROXY_UNITS", "TF_LAST_UNITS")
    applied = " ".join(deploy[key] for key in keys).split()
    removed = f"{destroy['TF_DESTROY_FIRST_UNITS']} {destroy['TF_DESTROY_LAST_UNITS']}".split()
    every = {p.name for p in UNITS.iterdir() if p.is_dir()}
    assert set(applied) == every - {"history"} and len(applied) == 9
    assert removed == applied[::-1]
    dynamo = ["security", *f"{deploy['TF_APP_UNITS_DYNAMODB']} {deploy['TF_LAST_UNITS_DYNAMODB']}".split()]
    assert set(dynamo) == every - {"database", "proxytarget", "rotation"} and len(dynamo) == 7
    gone = f"{destroy['TF_DESTROY_FIRST_UNITS_DYNAMODB']} {destroy['TF_DESTROY_LAST_UNITS_DYNAMODB']}".split()
    assert set(gone) == set(dynamo) - {"history"}
    for order in (applied, dynamo):
        for name in order:
            hcl = (UNITS.parent / "common" / f"{name}.hcl").read_text(encoding="utf-8")
            needs = [line.split('"')[1] for line in hcl.splitlines() if line.startswith('dependency "')]
            assert all(order.index(other) < order.index(name) for other in needs if other in order), name
    ci = workflow("ci.yml")["env"]
    for key in ("TERRAFORM_VERSION", "TERRAGRUNT_VERSION", "TERRAGRUNT_SHA256"):
        assert deploy[key] == destroy[key] == ci[key]


def test_deploy_writes_the_secrets_after_their_unit_and_waits_before_rotation() -> None:
    jobs = workflow("deploy.yml")["jobs"]
    first = [s.get("name") for s in jobs["deploy"]["steps"]]
    order = [
        "Owner guard (one tool per environment)",
        "Terraform: contract preflight",
        "Terraform: the secret names are free",
        "Terraform: security unit",
        "Terraform: first values of the two secrets",
        "Terraform: application units",
        "Publish the chart values",
    ]
    assert [name for name in first if name in order] == order
    last = [s.get("name") for s in jobs["status-calculator"]["steps"]]
    order = [
        "Terraform: proxy target unit",
        "Terraform: wait for the proxy target",
        "Discover the alarm dimensions",
        "Terraform: rotation and alarms units",
    ]
    assert [name for name in last if name in order] == order
    caller: dict[Any, Any] = workflow("deploy-dev.yml")
    mode = caller[True]["workflow_dispatch"]["inputs"]["mode"]  # PyYAML reads the key `on` as True
    assert mode["default"] == "deploy" and mode["options"] == ["deploy", "review-only"]
    assert caller["jobs"]["deploy"]["with"]["dry_run"] == "${{ inputs.mode == 'review-only' }}"


def test_every_step_that_runs_units_gets_what_the_unit_files_read() -> None:
    """Terragrunt evaluates the security unit (SUPPORT_EMAIL) for every unit that depends on it."""
    found = 0
    for name in ("deploy.yml", "destroy.yml"):
        for job in workflow(name)["jobs"].values():
            for item in job.get("steps", []):
                if item.get("uses") != "./.github/actions/tf-units":
                    continue
                found += 1
                assert item["env"]["SUPPORT_EMAIL"] == "${{ secrets.SUPPORT_EMAIL }}", item["name"]
                applies_rotation = item["with"]["mode"] in ("deploy", "review-only")
                if applies_rotation and ("LAST_UNITS" in item["with"]["units"]):
                    assert item["env"]["TG_ROTATION_ZIP"].endswith("db-rotation.zip"), item["name"]
    assert found == 7


def test_a_terraform_destroy_waits_for_the_load_balancer_before_any_unit() -> None:
    steps = workflow("destroy.yml")["jobs"]["destroy"]["steps"]
    names = [s.get("name", "") for s in steps]
    gone = names.index("Terraform: wait for the load balancer to be gone and remove the registration")
    units_steps = [i for i, s in enumerate(steps) if s.get("uses") == "./.github/actions/tf-units"]
    assert len(units_steps) == 2 and gone < units_steps[0] and "wait-gone" in steps[gone]["run"]
    assert "owner.outputs.owner == 'terraform'" in steps[gone]["if"] and "mode == 'destroy'" in steps[gone]["if"]
    for index in units_steps:
        assert steps[index]["with"]["mode"] == "${{ inputs.mode == 'destroy' && 'destroy' || 'destroy-plan' }}"
        assert steps[index - 1]["uses"].startswith("aws-actions/configure-aws-credentials@")
    assert not any("always()" in str(s.get("if", "")) for s in steps)  # a failed wait stops everything after it


def test_settings_the_blocks_do_not_report_are_fixed_in_the_components() -> None:
    """The simulated tests cannot see these: the block outputs do not expose them."""
    components = UNITS.parents[1] / "components"
    fixed = {
        "security": [
            "restrict_to_caller_account = true",
            'grant_via_services         = ["rds", "secretsmanager", "ecr"]',
            "log_group_arn_patterns     = local.key_log_group_arns",
        ],
        "rotation": ["trust_source_account      = true"],
        "history": ['hash_key    = "pk"', 'range_key   = "sk"', "kms_key_arn = module.key.key_arn"],
    }
    for unit, lines in fixed.items():
        body = (components / unit / "main.tf").read_text(encoding="utf-8")
        for line in lines:
            assert f"  {line}\n" in body, (unit, line)
