"""Static checks of the workflows of the calculator (spec 003, task M4.5): triggers, pinned actions, secrets, order."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import REPO

WORKFLOWS = REPO / ".github" / "workflows"
SHA_PINNED = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
SECRET_REFERENCE = re.compile(r"\$\{\{\s*secrets\.([A-Za-z0-9_]+)\s*\}\}")
ACCOUNT_NUMBER = re.compile(r"(?<![0-9])[0-9]{12}(?![0-9])")
ALL = sorted(path.name for path in WORKFLOWS.glob("*.yml"))


def text(name: str) -> str:
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def ci_text() -> str:
    """ci.yml and the script that holds the commands of its jobs."""
    return text("ci.yml") + (REPO / "scripts" / "ci_local.sh").read_text(encoding="utf-8")


def load(name: str) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(text(name))
    return data


def triggers(workflow: dict[str, Any]) -> dict[str, Any]:
    """PyYAML reads the key `on` as True."""
    raw: dict[Any, Any] = workflow
    value = raw.get("on", raw.get(True))
    if isinstance(value, dict):
        return value
    return {key: None for key in ([value] if isinstance(value, str) else list(value or []))}


def steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    return list(job.get("steps", []))


def step_index(job: dict[str, Any], fragment: str) -> int:
    for index, step in enumerate(steps(job)):
        if fragment in step.get("name", "") or fragment in step.get("run", ""):
            return index
    raise AssertionError(f"no step with {fragment!r}")


def run_text(workflow: dict[str, Any]) -> str:
    return "\n".join(step.get("run", "") for job in workflow["jobs"].values() for step in steps(job))


# --------------------------------------------------------------------------- every workflow
@pytest.mark.parametrize("name", ALL)
def test_every_action_is_pinned_by_commit_and_no_account_number_is_written(name: str) -> None:
    for job in load(name)["jobs"].values():
        for step in steps(job):
            if "uses" in step and step["uses"].startswith("./"):
                action = (REPO / step["uses"].removeprefix("./") / "action.yml").read_text(encoding="utf-8")
                inner = re.findall(r"^\s*(?:- )?uses: (\S+)", action, re.MULTILINE)
                assert all(SHA_PINNED.match(used) for used in inner), (name, step["uses"])
            elif "uses" in step:
                assert SHA_PINNED.match(step["uses"]), (name, step["uses"])
        if "uses" in job and job["uses"].startswith("./"):
            assert (REPO / job["uses"].removeprefix("./")).is_file()
    assert not ACCOUNT_NUMBER.findall(text(name).replace("000000000000", "")), name


@pytest.mark.parametrize("name", ALL)
def test_no_workflow_uses_a_long_lived_aws_key_or_prints_a_secret(name: str) -> None:
    body = text(name)
    assert "AWS_ACCESS_KEY_ID" not in body and "AWS_SECRET_ACCESS_KEY" not in body
    for line in body.splitlines():
        if re.match(r"\s*(echo|printf)\b", line):
            assert not SECRET_REFERENCE.search(line), (name, line)


@pytest.mark.parametrize("name", ["deploy.yml", "destroy.yml"])
def test_aws_access_is_oidc_only_and_the_account_is_checked_and_masked(name: str) -> None:
    body = text(name)
    assert "role-to-assume: ${{ secrets.ROLE_ARN }}" in body
    assert "mask-aws-account-id: true" in body
    assert body.count("Verify target AWS account") == body.count("- name: Configure AWS Credentials")
    # a renewal repeats the verified step of its job, so it needs no second account check
    for job in load(name)["jobs"].values():
        aws = [s for s in job.get("steps", []) if "configure-aws-credentials@" in s.get("uses", "")]
        assert all((s["uses"], s["with"]) == (aws[0]["uses"], aws[0]["with"]) for s in aws)
    assert "::add-mask::$ACTUAL_ACCOUNT" in body


def test_the_platform_is_never_named_except_through_the_contract() -> None:
    for name in ALL:
        for line in text(name).splitlines():
            words = re.sub(r"--platform|platforms:|linux/arm64", "", line.lower())
            if "platform" in words and not line.lstrip().startswith("#"):
                assert "/platform/" in line, (name, line)
    assert "nubesegura-aws-eks-platform" not in "".join(text(name) for name in ALL)


# --------------------------------------------------------------------------- deploy
def test_deploy_is_reusable_and_the_callers_gate_prod_on_main_with_a_dry_run_first() -> None:
    deploy = load("deploy.yml")
    assert set(triggers(deploy)) == {"workflow_call"}
    assert deploy["permissions"] == {"id-token": "write", "contents": "read"}
    dev, prod = load("deploy-dev.yml"), load("deploy-prod.yml")
    assert set(triggers(dev)) == {"workflow_dispatch"}
    assert set(triggers(prod)) == {"push", "workflow_dispatch"} and triggers(prod)["push"] == {"branches": ["main"]}
    jobs = prod["jobs"]
    assert jobs["plan"]["with"]["dry_run"] is True and jobs["apply"]["with"]["dry_run"] is False
    assert jobs["plan"]["needs"] == "ci" and jobs["apply"]["needs"] == "plan"
    assert all(job["if"] == "${{ github.ref == 'refs/heads/main' }}" for job in jobs.values())
    assert dev["jobs"]["deploy"]["needs"] == "ci"
    assert dev["concurrency"]["group"] == "deploy-dev" and prod["concurrency"]["group"] == "deploy-prod"


def test_deploy_refuses_other_environments_and_prod_outside_main_before_anything_else() -> None:
    job = load("deploy.yml")["jobs"]["deploy"]
    first = steps(job)[0]
    assert "refs/heads/main" in first["run"] and "not supported" in first["run"]
    assert step_index(job, "Checkout") == 2  # step 1 is the prod apply refusal (until M5.3 and M7)


def test_the_contract_preflight_is_inside_the_deploy_script_before_every_change_set() -> None:
    body = run_text(load("deploy.yml"))
    assert "cfn_deploy.py deploy" in body and "--github-environment" in body
    deploy = load("deploy.yml")["jobs"]["deploy"]
    assert step_index(deploy, "Verify target AWS account") < step_index(deploy, "Dry run")
    assert step_index(deploy, "Owner guard") < step_index(deploy, "Dry run") < step_index(deploy, "Deploy the stacks")


def test_support_email_reaches_the_script_by_name_only() -> None:
    body = text("deploy.yml")
    assert "SUPPORT_EMAIL: ${{ secrets.SUPPORT_EMAIL }}" in body
    assert "ELB_LOG_DELIVERY_ACCOUNT_ID" not in body
    # plus the two Terraform steps that plan the unit security
    assert body.count("SUPPORT_EMAIL: ${{ secrets.SUPPORT_EMAIL }}") == body.count("cfn_deploy.py deploy") + 5


def test_the_chart_values_are_published_after_the_stacks_and_before_the_image_and_the_release() -> None:
    job = load("deploy.yml")["jobs"]["deploy"]
    published = step_index(job, "gitops_values.py publish")
    assert step_index(job, "Deploy the stacks") < published < step_index(job, "Build and push")
    body = text("deploy.yml")
    assert "alb-frontend-security-group-id" in body and "ingress.securityGroupId" in body
    assert "ingress.backendSecurityGroupId" not in body  # H-2: the platform passes it as a Helm parameter
    assert "COGNITO_USER_POOL_ID: ${{ vars.COGNITO_USER_POOL_ID }}" in body


def test_credentials_are_renewed_before_the_long_steps_of_both_jobs() -> None:
    jobs = load("deploy.yml")["jobs"]
    deploy, status = jobs["deploy"], jobs["status-calculator"]
    assert step_index(deploy, "Publish the chart values") < step_index(deploy, "Renew AWS")
    assert step_index(deploy, "Renew AWS") < step_index(deploy, "Log in to the image registry")
    assert step_index(status, "backend_registry.py publish") < step_index(status, "Renew AWS")
    assert step_index(status, "Renew AWS") < step_index(status, '--only "$PROXY_UNIT"')
    assert step_index(status, '--only "$PROXY_UNIT"') < step_index(status, '--only "$LAST_UNIT"')
    assert status["timeout-minutes"] == 90


def test_the_image_is_pushed_by_digest_with_an_immutable_tag_and_pulls_nothing_from_the_platform() -> None:
    job = load("deploy.yml")["jobs"]["deploy"]
    build = steps(job)[step_index(job, "Build and push")]["run"]
    assert "--platform linux/arm64" in build and "containerimage.digest" in build and "IMAGE_TAG" in build
    login = steps(job)[step_index(job, "Log in to the image registry")]["run"]
    assert "--unit registry" in login  # the repository of this repository's registry stack
    assert "platform" not in build.replace("--platform", "") and "platform" not in login
    dockerfile = (REPO / "src" / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert "dkr.ecr" not in dockerfile and re.search(r"ARG PYTHON_IMAGE=python:[^@\s]+@sha256:[0-9a-f]{64}", dockerfile)


def test_the_lane_orders_deploy_record_registration_then_alarms() -> None:
    jobs = load("deploy.yml")["jobs"]
    assert jobs["record-release"]["needs"] == "deploy" and jobs["status-calculator"]["needs"] == "record-release"
    status = jobs["status-calculator"]
    registry = step_index(status, "backend_registry.py publish")
    discover = step_index(status, "discover_targets.py")
    alarms = step_index(status, '--only "$LAST_UNIT"')
    assert registry < discover < alarms
    assert alarms == len(steps(status)) - 2  # only the summary follows the alarms stack


def test_backend_registry_publish_waits_for_the_load_balancer_by_the_repository_tag() -> None:
    status = load("deploy.yml")["jobs"]["status-calculator"]
    command = steps(status)[step_index(status, "backend_registry.py publish")]["run"]
    assert "--repo-name" in command and "--timeout" in command and "TAG_REPO_NAME" in command


def test_the_recording_job_has_no_permission_a_pinned_token_action_and_one_group_per_environment() -> None:
    job = load("deploy.yml")["jobs"]["record-release"]
    assert job["permissions"] == {}
    assert job["concurrency"] == {"group": "calculator-config-${{ inputs.environment }}", "cancel-in-progress": False}
    token = steps(job)[step_index(job, "Mint a token")]
    assert (
        token["uses"].startswith("actions/create-github-app-token@") and token["with"]["permission-contents"] == "write"
    )
    record = steps(job)[step_index(job, "Record the release")]
    assert "--app calculator --mode release" in record["run"] and record["env"]["GITOPS_TOKEN"]
    assert "private-key: ${{ secrets.GITOPS_APP_PRIVATE_KEY }}" in text("deploy.yml")
    assert "checkout" not in " ".join(s.get("uses", "") for s in steps(job)[:3])  # tools come from the artifact


def test_the_dry_run_executes_nothing_after_the_stack_checks() -> None:
    jobs = load("deploy.yml")["jobs"]
    for name in ("record-release", "status-calculator"):
        assert jobs[name]["if"] == "${{ !inputs.dry_run }}"
    deploy = jobs["deploy"]
    for fragment in (
        "Publish the chart values",
        "Build and push",
        "Log in to the image registry",
        "Renew AWS",
    ):
        assert steps(deploy)[step_index(deploy, fragment)]["if"] == "${{ !inputs.dry_run }}"
    stacks = steps(deploy)[step_index(deploy, "Deploy the stacks")]
    assert stacks["if"] == "${{ env.IAC_TOOL == 'cloudformation' && !inputs.dry_run }}"
    dry = steps(deploy)[step_index(deploy, "Dry run")]
    assert "inputs.environment == 'prod'" in dry["if"] and "--dry-run" in dry["run"]


def test_the_alarm_stack_is_the_last_unit_and_is_not_part_of_the_first_deployment_range() -> None:
    body = load("deploy.yml")
    assert body["env"]["THROUGH_UNIT"] == "storage" and body["env"]["LAST_UNIT"] == "alarms"
    import json

    units = [
        e["unit"]
        for e in json.loads((REPO / "aws" / "templates" / "stacks.json").read_text("utf-8"))["environments"]["dev"]
    ]
    assert units[-1] == body["env"]["LAST_UNIT"]
    assert units[units.index(body["env"]["THROUGH_UNIT"]) + 1 :] == [
        body["env"]["PROXY_UNIT"],
        body["env"]["LAST_UNIT"],
    ]


# --------------------------------------------------------------------------- destroy
def test_destroy_is_manual_dev_only_with_plan_as_default_and_a_typed_confirmation() -> None:
    destroy = load("destroy.yml")
    assert set(triggers(destroy)) == {"workflow_dispatch"}
    assert triggers(destroy)["workflow_dispatch"]["inputs"]["mode"]["default"] == "plan"
    body = text("destroy.yml")
    assert "refs/heads/develop" in body and "To destroy, type the repository name" in body
    assert "environment: dev" in body and "environment: prod" not in body


def test_destroy_order_is_application_then_calculator_stacks_then_values_then_the_leftover_check() -> None:
    jobs = load("destroy.yml")["jobs"]
    assert jobs["destroy"]["needs"] == "disable-application"
    disable = steps(jobs["disable-application"])[step_index(jobs["disable-application"], "enabled false")]
    assert "--mode disable" in disable["run"] and "--app calculator" in disable["run"]
    job = jobs["destroy"]
    plan = step_index(job, "destroy --env dev --mode plan")
    destroy = step_index(job, "destroy --env dev --mode destroy")
    values = step_index(job, "gitops_values.py delete")
    leftovers = step_index(job, "post_destroy_check.py")
    assert plan < destroy < values < leftovers
    assert steps(job)[destroy]["if"].startswith("${{ inputs.mode == 'destroy'")
    assert steps(job)[plan].get("if", "").startswith("steps.owner.outputs.owner")


def test_the_application_is_disabled_only_in_destroy_mode_and_the_plan_still_runs() -> None:
    jobs = load("destroy.yml")["jobs"]
    assert jobs["disable-application"]["if"] == "${{ inputs.mode == 'destroy' && inputs.scope != 'unused-store' }}"
    assert "always()" in jobs["destroy"]["if"] and "skipped" in jobs["destroy"]["if"]


def test_the_leftover_check_is_for_calculator_resources_and_exit_3_is_incomplete() -> None:
    body = text("destroy.yml")
    assert "post_destroy_check.py --repo-name" in body and "--context oecalc" in body
    assert "INCOMPLETE (exit 3)" in body
    assert "--idc-region" not in body and "--connection-parameter" not in body


def test_destroy_never_touches_the_platform_or_the_configuration_repository_except_to_disable() -> None:
    body = text("destroy.yml")
    assert "unregister" not in body and "helm" not in body and "kubectl" not in body
    clones = [line for line in body.splitlines() if "repository: ${{" in line]
    assert len(clones) == 1  # one clone of the configuration repository, in the disabling job only


# --------------------------------------------------------------------------- ci
def test_ci_uses_the_working_sam_config_form_and_no_stale_access_log_value() -> None:
    body = ci_text()
    assert "--config-file ../samconfig.toml" in body and "--config-file aws/samconfig.toml" not in body
    assert "ingress.accessLogs" not in body
    assert "ingress.backendSecurityGroupId" in body


def test_ci_pulls_postgres_from_a_second_registry_and_runs_on_push_only_on_the_main_branches() -> None:
    assert triggers(load("ci.yml"))["push"] == {"branches": ["develop", "main"]}
    start = next(s for s in load("ci.yml")["jobs"]["python-core"]["steps"] if s.get("name") == "Start PostgreSQL")
    assert "docker.io/${POSTGRES_IMAGE#public.ecr.aws/docker/}" in start["run"]
    assert "@sha256:" in load("ci.yml")["env"]["POSTGRES_IMAGE"]


def test_ci_has_the_application_jobs_and_none_of_the_platform_ones() -> None:
    jobs = load("ci.yml")["jobs"]
    assert set(jobs) == {"iac", "python-core", "chart", "image", "terraform"}
    for name, job in jobs.items():
        assert steps(job)[-1]["run"].strip() == f"bash scripts/ci_local.sh {name}"
    body = ci_text()
    assert "gitops-definitions" not in body and "src/scheduler" not in body


def test_ci_installs_pinned_helm_with_checksum_and_shellcheck() -> None:
    body = ci_text()
    assert (
        "sha256sum -c -" in body
        and "HELM_AMD64_SHA256" in body
        and "shellcheck -S warning scripts/loadtest/run.sh" in body
    )


def test_ci_checks_the_migrations_sql_and_types_the_scripts() -> None:
    body = ci_text()
    assert "scripts/check_migrations_sql.py" in body and "mypy --config-file pyproject.toml scripts" in body
    assert "--cov-fail-under=85" in body


def test_ci_is_reusable_by_the_deploy_callers() -> None:
    assert "workflow_call" in triggers(load("ci.yml"))


# --------------------------------------------------------------------------- review fixes
def test_the_recording_job_runs_the_script_where_the_artifact_puts_it() -> None:
    """The artifact root is the common folder of the uploaded files, so the folder name is not part of the path."""
    jobs = load("deploy.yml")["jobs"]
    upload = steps(jobs["deploy"])[step_index(jobs["deploy"], "Keep the recording scripts")]
    uploaded = [line.strip() for line in upload["with"]["path"].splitlines() if line.strip()]
    root = {str(Path(name).parent) for name in uploaded}
    assert len(root) == 1  # a single folder: the action keeps names relative to it
    download = steps(jobs["record-release"])[step_index(jobs["record-release"], "Get the recording scripts")]
    folder = download["with"]["path"]
    command = steps(jobs["record-release"])[step_index(jobs["record-release"], "Record the release")]["run"]
    expected = [f"{folder}/{Path(name).name}" for name in uploaded if name.endswith("release_record.py")]
    assert expected and f"python3 {expected[0]} " in command
    assert f"{folder}/{root.pop()}/" not in command  # the old path: tools/scripts/release_record.py


def test_the_recording_job_can_open_a_pull_request_with_the_app_token_of_its_environment() -> None:
    job = load("deploy.yml")["jobs"]["record-release"]
    assert job["environment"] == "${{ inputs.environment }}"
    mint = steps(job)[step_index(job, "Mint a token")]
    assert mint["with"]["permission-pull-requests"] == "write" and mint["with"]["permission-contents"] == "write"


def test_prod_apply_stays_refused_in_its_first_step_before_any_credential_until_prod_is_ready() -> None:
    job = load("deploy.yml")["jobs"]["deploy"]
    guard = steps(job)[step_index(job, "Refuse prod apply")]
    assert guard["if"] == "${{ inputs.environment == 'prod' && !inputs.dry_run }}"
    assert "exit 1" in guard["run"] and "M5.3" in guard["run"] and "M7" in guard["run"]
    assert step_index(job, "Refuse prod apply") < step_index(job, "Configure AWS Credentials")
    assert step_index(job, "Refuse prod apply") <= 1  # right after the environment and branch check


def test_the_prod_workflow_header_says_the_apply_guard_is_back_and_why() -> None:
    header = text("deploy-prod.yml").split("\non:")[0]
    assert "Refuse prod apply" in header and "M5.3" in header and "M7" in header
    assert "Until task M5.2" not in header


def test_the_wait_for_the_load_balancer_is_an_input_checked_before_use() -> None:
    body = load("deploy.yml")
    option = triggers(body)["workflow_call"]["inputs"]["load_balancer_wait_minutes"]
    assert option["type"] == "number" and option["default"] == 30
    status = body["jobs"]["status-calculator"]
    publish = steps(status)[step_index(status, "backend_registry.py publish")]
    assert publish["env"]["LB_WAIT_MINUTES"] == "${{ inputs.load_balancer_wait_minutes }}"
    assert "${{" not in publish["run"]  # the value reaches the shell through env only
    assert '--timeout "$wait_seconds"' in publish["run"] and "=~ ^[0-9]{1,2}$" in publish["run"]
    discover = steps(status)[step_index(status, "discover_targets.py")]
    assert "--wait-seconds" in discover["run"]


# --------------------------------------------------------------------------- secrets come from the job environment
def test_every_caller_passes_exactly_the_secrets_deploy_declares() -> None:
    declared = triggers(load("deploy.yml"))["workflow_call"]["secrets"]
    callers = [
        (name, job_name, job)
        for name in ALL
        for job_name, job in load(name)["jobs"].items()
        if job.get("uses") == "./.github/workflows/deploy.yml"
    ]
    assert {(name, job_name) for name, job_name, _ in callers} == {
        ("deploy-dev.yml", "deploy"),
        ("deploy-prod.yml", "plan"),
        ("deploy-prod.yml", "apply"),
    }
    for name, job_name, job in callers:
        assert job["secrets"] == {secret: f"${{{{ secrets.{secret} }}}}" for secret in declared}, (name, job_name)
    # A dry run has no recording job, so it must not require the key of the GitHub App.
    assert declared["GITOPS_APP_PRIVATE_KEY"]["required"] is False


def test_every_secret_deploy_reads_is_declared_and_none_is_inherited() -> None:
    declared = set(triggers(load("deploy.yml"))["workflow_call"]["secrets"])
    assert set(re.findall(r"secrets\.([A-Za-z0-9_]+)", str(load("deploy.yml")["jobs"]))) == declared
    for name in ALL:
        assert all(job.get("secrets") != "inherit" for job in load(name)["jobs"].values()), name


@pytest.mark.parametrize("name", ["deploy.yml", "destroy.yml"])
def test_no_job_reads_a_secret_without_a_github_environment(name: str) -> None:
    for job_name, job in load(name)["jobs"].items():
        if SECRET_REFERENCE.search(str(job)):
            assert job.get("environment"), (name, job_name)
    if name == "deploy.yml":
        for job in load(name)["jobs"].values():
            assert job["environment"] == "${{ inputs.environment }}"


# --------------------------------------------------------------------------- the two data stores (spec 005)
def test_the_data_store_is_checked_first_and_the_postgres_stacks_run_only_with_postgres() -> None:
    jobs = load("deploy.yml")["jobs"]
    for name in ("deploy", "status-calculator"):
        assert jobs[name]["env"]["DATA_STORE"] == "${{ vars.DATA_STORE || 'postgres' }}", name
    first = steps(jobs["deploy"])[0]["run"]
    assert '"$DATA_STORE:$TARGET" != "dynamodb:dev"' in first
    proxy = steps(jobs["status-calculator"])[step_index(jobs["status-calculator"], '--only "$PROXY_UNIT"')]
    assert "env.DATA_STORE == 'postgres'" in proxy["if"]
    named = {s.get("name"): s for name in ("deploy", "status-calculator") for s in steps(jobs[name])}
    for step in ("Terraform: proxy target unit", "Terraform: wait for the proxy target"):
        assert "env.DATA_STORE == 'postgres'" in named[step]["if"], step
    seed = named["Terraform: first values of the two secrets"]["run"]
    assert seed.index('if [ "$DATA_STORE" = "postgres" ]') < seed.index("app_secret_name") < seed.index("\nfi\n")


def test_the_removal_scope_never_disables_the_application_and_renews_before_the_database() -> None:
    destroy = load("destroy.yml")
    inputs = triggers(destroy)["workflow_dispatch"]["inputs"]
    assert inputs["scope"]["default"] == "environment" and inputs["store_test_passed"]["default"] is False
    jobs = destroy["jobs"]
    for name in ("disable-application", "destroy"):
        assert "inputs.scope != 'unused-store'" in jobs[name]["if"], name
    removal = jobs["remove-unused-store"]
    assert removal["if"] == "${{ inputs.scope == 'unused-store' }}" and removal["environment"] == "dev"
    first = step_index(removal, "--stage consumers")
    assert step_index(removal, "iac_owner_guard.py check") < first < step_index(removal, "Renew AWS")
    assert step_index(removal, "Renew AWS") < step_index(removal, "--stage database")
    commands = "".join(step.get("run", "") for step in steps(removal))
    assert "aws-sam-cli" not in commands and "package_rotation" not in commands  # no stack of the removal is SAM
