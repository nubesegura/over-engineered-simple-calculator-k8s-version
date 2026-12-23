"""Tests of scripts/cfn_deploy.py with a faked AWS and SAM command line (nothing reaches AWS)."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import cfn_deploy as deploy
import contract_check
import pytest
import yaml
from conftest import REPO, FakeCli, Reply

TAGS = {
    "team-owner": "nube-segura",
    "project-name": "over-engineered-calculator",
    "app-name": "calc-api",
    "repo-name": "over-engineered-simple-calculator-k8s-version",
    "env-type": "dev",
}
TEMPLATE = """\
Parameters:
  EnvType:
    Type: String
  Context:
    Type: String
    Default: oecalc
  VpcId:
    Type: AWS::SSM::Parameter::Value<AWS::EC2::VPC::Id>
  SupportEmail:
    Type: String
  FunctionTimeoutSeconds:
    Type: Number
    Default: 300
Resources:
  X:
    Type: AWS::SNS::Topic
"""
STACK = "stk-useast2-oecalc-eks-{unit}-{env}"


def stack_name(unit: str, env: str = "dev") -> str:
    return STACK.format(unit=unit, env=env)


def change(
    action: str, resource_type: str, replacement: str | None = None, details: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    detail: dict[str, Any] = {"Action": action, "ResourceType": resource_type, "LogicalResourceId": "X"}
    if replacement is not None:
        detail["Replacement"] = replacement
    if details is not None:
        detail["Details"] = details
    return {"ResourceChange": detail}


class ContractWorld:
    """The SSM side of the preflight: the platform parameters a platform deployment would have published."""

    def __init__(self, env: str = "dev") -> None:
        self.values: dict[str, str] = {
            f"/platform/{env}/{name}": "1.1.0" if name == "contract-version" else env if name == "env-type" else "x"
            for name in contract_check.CONTRACT_OWNERS
        }
        network = yaml.safe_load((contract_check.CHART_DIR / f"values-{env}.yaml").read_text(encoding="utf-8"))[
            "network"
        ]
        self.values[f"/platform/{env}/network/vpc-cidr"] = network["vpcCidr"]
        self.values[f"/platform/{env}/network/public-subnet-cidrs"] = ",".join(network["albCidrs"])

    def read(self, name: str) -> str | None:
        return self.values.get(name)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A small repository: security, network and a SAM unit, with the five tags in both parameter files."""
    (tmp_path / "aws" / "templates").mkdir(parents=True)
    (tmp_path / "aws" / "parameters").mkdir()
    for name in ("security", "network", "rotation"):
        (tmp_path / "aws" / "templates" / f"{name}.yaml").write_text(TEMPLATE, encoding="utf-8")

    def entry(unit: str, env: str) -> dict[str, Any]:
        return {
            "unit": unit,
            "stack": stack_name(unit, env),
            "template": f"aws/templates/{unit}.yaml",
            "sam": unit == "rotation",
        }

    environments = {env: [entry(unit, env) for unit in ("security", "network", "rotation")] for env in ("dev", "prod")}
    (tmp_path / "aws" / "templates" / "stacks.json").write_text(
        json.dumps({"environments": environments}), encoding="utf-8"
    )
    for env in ("dev", "prod"):
        config = {
            "Parameters": {
                "EnvType": env,
                "Context": "oecalc",
                "RegionCode": "useast2",
                "VpcId": f"/platform/{env}/network/vpc-id",
            },
            "Tags": {**TAGS, "env-type": env},
        }
        (tmp_path / "aws" / "parameters" / f"{env}.json").write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.setattr(deploy, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(deploy, "AWS_DIR", tmp_path / "aws")
    monkeypatch.setattr(deploy, "STACKS_FILE", tmp_path / "aws" / "templates" / "stacks.json")
    monkeypatch.setattr(deploy, "BUILD_DIR", tmp_path / ".aws-sam")
    monkeypatch.setenv("SUPPORT_EMAIL", "owner@example.invalid")
    for variable in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(variable, raising=False)
    return tmp_path


@pytest.fixture(autouse=True)
def contract(monkeypatch: pytest.MonkeyPatch) -> dict[str, ContractWorld]:
    """The preflight reads the fake platform parameters of the environment (dev and prod both complete)."""
    worlds = {"dev": ContractWorld("dev"), "prod": ContractWorld("prod")}

    def read(name: str) -> str | None:
        return worlds["prod" if name.startswith("/platform/prod/") else "dev"].read(name)

    monkeypatch.setattr(deploy, "boto3_reader", lambda *_a, **_k: read)
    return worlds


def deploy_args(env: str, *extra: str) -> list[str]:
    return ["deploy", "--env", env, "--github-environment", env, *extra]


class World:
    """Scripted CloudFormation: stack statuses, change sets and what each stack holds."""

    def __init__(self, cli: FakeCli, statuses: dict[str, str] | None = None) -> None:
        self.cli = cli
        self.statuses: dict[str, str] = dict(statuses or {})
        self.change_set: dict[str, Any] = {
            "Status": "CREATE_COMPLETE",
            "Changes": [change("Add", "AWS::SNS::Topic")],
        }
        self.outputs: dict[str, dict[str, str]] = {}
        self.resources: dict[str, list[dict[str, Any]]] = {}
        self.templates: dict[str, dict[str, Any]] = {}
        self.protected: set[str] = set()
        self.parameters: dict[str, dict[str, str]] = {}
        self.delete_fails: set[str] = set()
        self.created: list[dict[str, Any]] = []
        cli.on("cloudformation describe-stacks", self.describe_stacks)
        cli.on("cloudformation create-change-set", self.create_change_set)
        cli.on("cloudformation describe-change-set", lambda _a: self.change_set)
        cli.on("cloudformation execute-change-set", self.execute)
        cli.on("cloudformation delete-change-set", Reply())
        cli.on("cloudformation update-termination-protection", self.set_protection)
        cli.on("cloudformation list-stack-resources", self.list_resources)
        cli.on("cloudformation get-template", self.get_template)
        cli.on("cloudformation delete-stack", self.delete_stack)
        cli.on("cloudformation describe-stack-events", self.events)
        self.log_groups: list[str] = []
        cli.on("logs describe-log-groups", lambda _a: {"logGroups": [{"logGroupName": n} for n in self.log_groups]})
        cli.on("logs delete-log-group", self.delete_log_group)
        cli.on("sam build", Reply())
        cli.on("sam package", Reply())

    @staticmethod
    def stack_of(args: list[str]) -> str:
        return args[args.index("--stack-name") + 1]

    def describe_stacks(self, args: list[str]) -> Reply:
        stack = self.stack_of(args)
        if stack not in self.statuses:
            return Reply(returncode=254, stderr=f"Stack with id {stack} does not exist")
        outputs = [{"OutputKey": k, "OutputValue": v} for k, v in self.outputs.get(stack, {}).items()]
        live = [{"ParameterKey": k, "ParameterValue": v} for k, v in self.parameters.get(stack, {}).items()]
        body = {
            "Stacks": [
                {
                    "Parameters": live,
                    "StackStatus": self.statuses[stack],
                    "Outputs": outputs,
                    "EnableTerminationProtection": stack in self.protected,
                }
            ]
        }
        return Reply(body)

    def create_change_set(self, args: list[str]) -> Reply:
        self.last_type = args[args.index("--change-set-type") + 1]
        self.last_stack = self.stack_of(args)
        tags = json.loads(Path(args[args.index("--tags") + 1].removeprefix("file://")).read_text("utf-8"))
        parameters = json.loads(Path(args[args.index("--parameters") + 1].removeprefix("file://")).read_text("utf-8"))
        self.created.append({"stack": self.last_stack, "tags": tags, "parameters": parameters, "type": self.last_type})
        return Reply({"Id": "cs"})

    def execute(self, args: list[str]) -> Reply:
        self.statuses[self.stack_of(args)] = "CREATE_COMPLETE" if self.last_type == "CREATE" else "UPDATE_COMPLETE"
        return Reply()

    def set_protection(self, args: list[str]) -> Reply:
        stack = self.stack_of(args)
        if "--enable-termination-protection" in args:
            self.protected.add(stack)
        else:
            self.protected.discard(stack)
        return Reply()

    def list_resources(self, args: list[str]) -> Reply:
        return Reply({"StackResourceSummaries": self.resources.get(self.stack_of(args), [])})

    def get_template(self, args: list[str]) -> Reply:
        return Reply({"TemplateBody": self.templates.get(self.stack_of(args), {})})

    def delete_stack(self, args: list[str]) -> Reply:
        stack = self.stack_of(args)
        self.statuses[stack] = "DELETE_FAILED" if stack in self.delete_fails else "DELETE_COMPLETE"
        if self.statuses[stack] == "DELETE_COMPLETE":
            del self.statuses[stack]
        return Reply()

    def delete_log_group(self, args: list[str]) -> Reply:
        name = args[args.index("--log-group-name") + 1]
        self.log_groups.remove(name)
        return Reply()

    def events(self, _args: list[str]) -> Reply:
        return Reply(
            {
                "StackEvents": [
                    {
                        "LogicalResourceId": "Vpc",
                        "ResourceStatus": "DELETE_FAILED",
                        "ResourceStatusReason": "has dependencies",
                    },
                    {"LogicalResourceId": "Ok", "ResourceStatus": "DELETE_COMPLETE"},
                ]
            }
        )


def passing() -> contract_check.PreflightPass:
    return contract_check.PreflightPass(env="dev", contract_version="1.1.0")


def deploy_one(unit: str = "security", env: str = "dev") -> bool:
    return deploy.deploy_stack(env, deploy.find_entry(env, unit), "1", "1", passing_for(env))


def passing_for(env: str) -> contract_check.PreflightPass:
    return contract_check.PreflightPass(env=env, contract_version="1.1.0")


# --------------------------------------------------------------------------- no change set without the preflight
@pytest.mark.parametrize("proof", [None, "passed", contract_check.PreflightPass(env="prod", contract_version="1.1.0")])
def test_a_change_set_is_never_created_without_a_passing_preflight_for_the_environment(
    repo: Path, cli: FakeCli, proof: Any
) -> None:
    World(cli)
    with pytest.raises(deploy.DeployError, match="no passing contract preflight for dev"):
        deploy.create_change_set(
            "dev", stack_name("security"), "cs", "CREATE", repo / "aws" / "templates" / "security.yaml", [], [], proof
        )
    assert not cli.called("cloudformation create-change-set")


def test_deploy_stack_passes_its_proof_to_the_change_set_creation(repo: Path, cli: FakeCli) -> None:
    World(cli)
    with pytest.raises(deploy.DeployError, match="no passing contract preflight for dev"):
        deploy.deploy_stack("dev", deploy.find_entry("dev", "security"), "1", "1", passing_for("prod"))
    assert not cli.called("cloudformation create-change-set")


def test_a_missing_platform_parameter_stops_the_deployment_before_any_aws_write(
    repo: Path, cli: FakeCli, contract: dict[str, ContractWorld], capsys: pytest.CaptureFixture[str]
) -> None:
    World(cli)
    del contract["dev"].values["/platform/dev/network/vpc-id"]
    assert deploy.main(deploy_args("dev")) == 1
    out = capsys.readouterr().out
    assert "Platform parameter /platform/dev/network/vpc-id is missing" in out
    assert "stk-useast2-platform-network-dev" in out
    assert "no change set was created" in out
    assert not cli.called("cloudformation create-change-set")
    assert not cli.called("sam build")


def test_the_preflight_compares_the_github_environment(
    repo: Path, cli: FakeCli, capsys: pytest.CaptureFixture[str]
) -> None:
    World(cli)
    assert deploy.main(["deploy", "--env", "dev", "--github-environment", "prod"]) == 1
    assert "Environment tier mismatch" in capsys.readouterr().out
    assert not cli.called("cloudformation create-change-set")


def test_an_unreadable_platform_parameter_prints_only_the_error_code(
    repo: Path, cli: FakeCli, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    World(cli)

    class DeniedError(Exception):
        response = {"Error": {"Code": "AccessDeniedException", "Message": "arn:aws:ssm:us-east-2:123456789012:x"}}

    def read(_name: str) -> str | None:
        raise DeniedError("secret detail 123456789012")

    monkeypatch.setattr(deploy, "boto3_reader", lambda *_a, **_k: read)
    assert deploy.main(deploy_args("dev")) == 1
    out = capsys.readouterr().out
    assert "AccessDeniedException" in out
    assert "123456789012" not in out and "secret detail" not in out
    assert not cli.called("cloudformation create-change-set")


# --------------------------------------------------------------------------- change set contract check
def test_add_and_in_place_modify_pass(repo: Path, cli: FakeCli) -> None:
    world = World(cli)
    world.change_set = {
        "Status": "CREATE_COMPLETE",
        "Changes": [change("Add", "AWS::S3::Bucket"), change("Modify", "AWS::Lambda::Function", "False")],
    }
    deploy_one()
    assert len(cli.called("cloudformation execute-change-set")) == 1


@pytest.mark.parametrize(
    ("bad", "label"),
    [
        (change("Remove", "AWS::S3::Bucket"), "removes X (AWS::S3::Bucket)"),
        (change("Modify", "AWS::EC2::SecurityGroup", "True"), "replaces X (AWS::EC2::SecurityGroup)"),
        (change("Modify", "AWS::RDS::DBInstance", "Conditional"), "replaces X (AWS::RDS::DBInstance)"),
        (
            change(
                "Modify",
                "AWS::EC2::SecurityGroup",
                "False",
                [{"ChangeSource": "ParameterReference", "CausingEntity": "VpcId"}],
            ),
            "platform contract value behind VpcId",
        ),
    ],
)
def test_deploy_stops_before_executing_a_remove_a_replacement_or_a_contract_change(
    repo: Path, cli: FakeCli, capsys: pytest.CaptureFixture[str], bad: dict[str, Any], label: str
) -> None:
    world = World(cli)
    world.change_set = {"Status": "CREATE_COMPLETE", "Changes": [change("Add", "AWS::SNS::Topic"), bad]}
    assert deploy.main(deploy_args("dev")) == 1
    out = capsys.readouterr().out
    assert label in out
    assert "left for review" in out
    assert not cli.called("cloudformation execute-change-set")


def test_the_check_reads_the_whole_paginated_change_set(
    repo: Path, cli: FakeCli, capsys: pytest.CaptureFixture[str]
) -> None:
    """A removal that is only on the second page must still stop the deployment."""
    World(cli)
    pages = [
        {"Status": "CREATE_COMPLETE", "Changes": [change("Add", "AWS::SNS::Topic")], "NextToken": "t"},
        {"Status": "CREATE_COMPLETE", "Changes": [change("Remove", "AWS::KMS::Key")]},
    ]
    calls: list[list[str]] = []

    def describe(args: list[str]) -> dict[str, Any]:
        calls.append(args)
        return pages[1] if "--next-token" in args else pages[0]

    cli.on("cloudformation describe-change-set", describe)
    with pytest.raises(deploy.DeployError, match="contract check refused"):
        deploy_one()
    assert "removes X (AWS::KMS::Key)" in capsys.readouterr().out
    assert len(calls) == 2
    assert "--next-token" in calls[1]
    assert not cli.called("cloudformation execute-change-set")


def test_the_checked_result_holds_every_change_and_no_next_token(
    repo: Path, cli: FakeCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    World(cli)
    cli.on(
        "cloudformation describe-change-set",
        [
            {"Status": "CREATE_COMPLETE", "Changes": [change("Add", "A")], "NextToken": "t"},
            {"Status": "CREATE_COMPLETE", "Changes": [change("Add", "B")]},
        ],
    )
    seen: list[Mapping[str, Any]] = []
    real = contract_check.require_safe_change_set

    def spy(page: Mapping[str, Any], names: frozenset[str]) -> None:
        seen.append(page)
        real(page, names)

    monkeypatch.setattr(deploy, "require_safe_change_set", spy)
    deploy_one()
    assert [c["ResourceChange"]["ResourceType"] for c in seen[0]["Changes"]] == ["A", "B"]
    assert not seen[0].get("NextToken")
    assert seen[0]["Status"] == "CREATE_COMPLETE"


def test_the_contract_values_named_by_the_parameter_file_are_passed_to_the_check(
    repo: Path, cli: FakeCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    World(cli)
    seen: list[frozenset[str]] = []
    real = contract_check.require_safe_change_set

    def spy_names(page: Mapping[str, Any], names: frozenset[str]) -> None:
        seen.append(names)
        real(page, names)

    monkeypatch.setattr(deploy, "require_safe_change_set", spy_names)
    deploy_one()
    assert seen == [frozenset({"VpcId"})]


def test_deploy_with_no_changes_executes_nothing(repo: Path, cli: FakeCli, capsys: pytest.CaptureFixture[str]) -> None:
    world = World(cli, {stack_name("security"): "CREATE_COMPLETE"})
    world.change_set = {
        "Status": "FAILED",
        "StatusReason": "The submitted information didn't contain changes.",
    }
    deploy_one()
    assert "no changes" in capsys.readouterr().out
    assert cli.called("cloudformation delete-change-set")
    assert not cli.called("cloudformation execute-change-set")


def test_deploy_stops_on_a_failed_change_set(repo: Path, cli: FakeCli) -> None:
    world = World(cli)
    world.change_set = {"Status": "FAILED", "StatusReason": "Template format error"}
    with pytest.raises(deploy.DeployError, match="Template format error"):
        deploy_one()


def test_change_set_name_is_unique_per_attempt_and_valid() -> None:
    first = deploy.change_set_name("123", "1", "network")
    assert first != deploy.change_set_name("123", "2", "network")
    assert deploy.change_set_name("1_2", "x y", "edge").replace("-", "").isalnum()


# --------------------------------------------------------------------------- deploy
def test_deploy_creates_stacks_in_order_and_runs_sam_for_the_sam_unit(
    repo: Path, cli: FakeCli, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(cli)
    assert deploy.main(deploy_args("dev")) == 0
    assert [c["stack"] for c in world.created] == [stack_name(u) for u in ("security", "network", "rotation")]
    assert len(cli.called("cloudformation execute-change-set")) == 3
    assert [c[1] for c in cli.called("sam")] == ["build", "package"]
    out = capsys.readouterr().out
    assert "Platform contract 1.1.0 is complete for dev" in out
    assert "Next step in shared-resources" in out
    assert "owner@example.invalid" not in out


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_every_stack_gets_the_five_mandatory_tags(repo: Path, cli: FakeCli, env: str) -> None:
    world = World(cli)
    assert deploy.main(deploy_args(env)) == 0
    assert len(world.created) == 3
    for created in world.created:
        tags = {t["Key"]: t["Value"] for t in created["tags"]}
        assert set(tags) == set(deploy.MANDATORY_TAGS), created["stack"]
        assert tags["env-type"] == env
        assert tags["repo-name"] == TAGS["repo-name"]


@pytest.mark.parametrize("missing", list(TAGS))
def test_a_parameter_file_without_one_of_the_five_tags_is_refused(repo: Path, cli: FakeCli, missing: str) -> None:
    World(cli)
    path = repo / "aws" / "parameters" / "dev.json"
    config = json.loads(path.read_text("utf-8"))
    del config["Tags"][missing]
    path.write_text(json.dumps(config), encoding="utf-8")
    assert deploy.main(deploy_args("dev")) == 1
    assert not cli.called("cloudformation create-change-set")


def test_a_tag_with_a_blank_value_or_the_wrong_environment_is_refused(repo: Path) -> None:
    path = repo / "aws" / "parameters" / "dev.json"
    config = json.loads(path.read_text("utf-8"))
    config["Tags"]["team-owner"] = " "
    path.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(deploy.DeployError, match="team-owner"):
        deploy.load_parameters("dev")
    config["Tags"]["team-owner"] = "nube-segura"
    config["Tags"]["env-type"] = "prod"
    path.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(deploy.DeployError, match="env-type 'prod': it must be 'dev'"):
        deploy.load_parameters("dev")
    path.write_text(json.dumps({"Parameters": {"EnvType": "dev"}}), encoding="utf-8")
    with pytest.raises(deploy.DeployError, match="no Tags block"):
        deploy.load_parameters("dev")


def test_the_real_parameter_files_carry_the_five_tags() -> None:
    for env in ("dev", "prod"):
        tags = deploy.load_parameters(env)["Tags"]
        assert set(tags) == set(deploy.MANDATORY_TAGS)
        assert tags["env-type"] == env


def test_deploy_through_stops_after_the_named_unit(repo: Path, cli: FakeCli) -> None:
    world = World(cli)
    assert deploy.main(deploy_args("dev", "--through", "network")) == 0
    assert [c["stack"] for c in world.created] == [stack_name("security"), stack_name("network")]


def test_deploy_only_deploys_one_unit(repo: Path, cli: FakeCli) -> None:
    world = World(cli)
    assert deploy.main(deploy_args("dev", "--only", "network")) == 0
    assert [c["stack"] for c in world.created] == [stack_name("network")]


def test_limit_stacks_only_selects_one_unit_and_rejects_unknown_ones() -> None:
    entries = [{"unit": "storage"}, {"unit": "alarms"}]
    assert deploy.limit_stacks(entries, None, "alarms") == [{"unit": "alarms"}]
    with pytest.raises(deploy.DeployError, match="unknown unit nope"):
        deploy.limit_stacks(entries, None, "nope")


def test_deploy_refuses_through_and_only_together(repo: Path, cli: FakeCli) -> None:
    World(cli)
    assert deploy.main(deploy_args("dev", "--through", "network", "--only", "network")) == 1
    assert not cli.called("cloudformation create-change-set")


def test_deploy_through_an_unknown_unit_is_an_error(repo: Path, cli: FakeCli) -> None:
    World(cli)
    assert deploy.main(deploy_args("dev", "--through", "nope")) == 1
    assert not cli.called("cloudformation create-change-set")


def test_limit_stacks_keeps_everything_by_default() -> None:
    entries = [{"unit": "a"}, {"unit": "b"}]
    assert deploy.limit_stacks(entries, None) == entries
    assert deploy.limit_stacks(entries, "a") == [{"unit": "a"}]


def test_a_disabled_unit_is_skipped(repo: Path, cli: FakeCli, capsys: pytest.CaptureFixture[str]) -> None:
    world = World(cli)
    path = repo / "aws" / "templates" / "stacks.json"
    data = json.loads(path.read_text("utf-8"))
    data["environments"]["dev"][1]["onlyIf"] = {"parameter": "Wanted", "equals": "true"}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert deploy.main(deploy_args("dev")) == 0
    assert stack_name("network") not in [c["stack"] for c in world.created]
    assert "skipped (Wanted is not true)" in capsys.readouterr().out


def test_deploy_prod_protects_stacks(repo: Path, cli: FakeCli) -> None:
    world = World(cli)
    assert deploy.main(deploy_args("prod")) == 0
    assert world.protected == {c["stack"] for c in world.created}


def test_deploy_updates_existing_stack_and_passes_parameters_and_tags(repo: Path, cli: FakeCli) -> None:
    world = World(cli, {stack_name("security"): "CREATE_COMPLETE"})
    deploy_one()
    created = world.created[0]
    assert created["type"] == "UPDATE"
    assert {p["ParameterKey"] for p in created["parameters"]} == {"EnvType", "Context", "VpcId", "SupportEmail"}
    assert {t["Key"] for t in created["tags"]} == set(TAGS)


@pytest.mark.parametrize(
    "status",
    ["ROLLBACK_FAILED", "DELETE_FAILED", "UPDATE_IN_PROGRESS", "CREATE_IN_PROGRESS",
     "UPDATE_ROLLBACK_FAILED", "UPDATE_ROLLBACK_IN_PROGRESS"],
)  # fmt: skip
def test_deploy_refuses_a_stack_in_a_bad_state(repo: Path, cli: FakeCli, status: str) -> None:
    World(cli, {stack_name("security"): status})
    with pytest.raises(deploy.DeployError, match=status):
        deploy_one()
    assert not cli.called("cloudformation delete-stack")


def test_rolled_back_stack_is_deleted_and_created_again(
    repo: Path, cli: FakeCli, capsys: pytest.CaptureFixture[str]
) -> None:
    stack = stack_name("security")
    world = World(cli, {stack: "ROLLBACK_COMPLETE"})
    cli.on(
        "cloudformation describe-stack-events",
        {
            "StackEvents": [
                {
                    "LogicalResourceId": "Policy",
                    "ResourceStatus": "CREATE_FAILED",
                    "ResourceStatusReason": "bad document for 123456789012",
                }
            ]
        },
    )
    deploy_one()
    out = capsys.readouterr().out
    assert "Policy CREATE_FAILED" in out and "123456789012" not in out
    calls = [c[1:3] for c in cli.calls if c[0] == "aws" and c[1] == "cloudformation"]
    assert calls.index(["cloudformation", "delete-stack"]) < calls.index(["cloudformation", "create-change-set"])
    assert world.last_type == "CREATE"
    assert world.statuses[stack] == "CREATE_COMPLETE"


def test_rolled_back_stack_that_cannot_be_deleted_stops_with_the_events(repo: Path, cli: FakeCli) -> None:
    stack = stack_name("security")
    world = World(cli, {stack: "ROLLBACK_COMPLETE"})
    world.delete_fails.add(stack)
    with pytest.raises(deploy.DeployError, match="DELETE_FAILED"):
        deploy_one()
    assert not cli.called("cloudformation create-change-set")


def test_wait_stack_reports_failed_events(repo: Path, cli: FakeCli, capsys: pytest.CaptureFixture[str]) -> None:
    World(cli, {"s": "UPDATE_ROLLBACK_COMPLETE"})
    with pytest.raises(deploy.DeployError, match="UPDATE_ROLLBACK_COMPLETE"):
        deploy.wait_stack("s", ("UPDATE_COMPLETE",))
    assert "Vpc DELETE_FAILED: has dependencies" in capsys.readouterr().out


def test_wait_stack_polls_while_in_progress(repo: Path, cli: FakeCli) -> None:
    statuses = ["UPDATE_IN_PROGRESS", "UPDATE_IN_PROGRESS", "UPDATE_COMPLETE"]
    cli.on("cloudformation describe-stacks", lambda _a: {"Stacks": [{"StackStatus": statuses.pop(0)}]})
    deploy.wait_stack("s", ("UPDATE_COMPLETE",))
    assert statuses == []


def test_wait_stack_times_out(repo: Path, cli: FakeCli, monkeypatch: pytest.MonkeyPatch) -> None:
    cli.on("cloudformation describe-stacks", {"Stacks": [{"StackStatus": "UPDATE_IN_PROGRESS"}]})
    monkeypatch.setattr(deploy, "STACK_TIMEOUT_SECONDS", -1)
    with pytest.raises(deploy.DeployError, match="timed out"):
        deploy.wait_stack("s", ("UPDATE_COMPLETE",))


def test_describe_failure_other_than_missing_stack_is_an_error(repo: Path, cli: FakeCli) -> None:
    cli.on("cloudformation describe-stacks", Reply(returncode=255, stderr="AccessDenied"))
    with pytest.raises(deploy.DeployError, match="AccessDenied"):
        deploy.stack_status("s")


def test_change_set_pages_are_joined(repo: Path, cli: FakeCli) -> None:
    pages = [
        {"Status": "CREATE_COMPLETE", "Changes": [change("Add", "A")], "NextToken": "t"},
        {"Status": "CREATE_COMPLETE", "Changes": [change("Add", "B")]},
    ]
    cli.on("cloudformation describe-change-set", pages)
    assert len(deploy.describe_change_set("s", "c")["Changes"]) == 2


def test_wait_change_set_polls_until_complete(repo: Path, cli: FakeCli) -> None:
    cli.on(
        "cloudformation describe-change-set",
        [{"Status": "CREATE_PENDING"}, {"Status": "CREATE_COMPLETE", "Changes": []}],
    )
    page = deploy.wait_change_set("s", "c")
    assert page is not None
    assert page["Status"] == "CREATE_COMPLETE"


# --------------------------------------------------------------------------- parameters and SAM
def test_parameters_come_from_the_file_and_environment(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CFN_PARAM_Context", "other")
    monkeypatch.setenv("CFN_PARAM_", "ignored")
    values = {
        p["ParameterKey"]: p["ParameterValue"]
        for p in deploy.stack_parameters("dev", repo / "aws" / "templates" / "security.yaml")
    }
    assert values == {
        "EnvType": "dev",
        "Context": "other",
        "VpcId": "/platform/dev/network/vpc-id",
        "SupportEmail": "owner@example.invalid",
    }


def test_a_parameter_without_value_or_default_is_an_error(repo: Path) -> None:
    (repo / "aws" / "templates" / "extra.yaml").write_text("Parameters:\n  Nope:\n    Type: String\n", encoding="utf-8")
    with pytest.raises(deploy.DeployError, match="Nope"):
        deploy.stack_parameters("dev", repo / "aws" / "templates" / "extra.yaml")


def test_parameter_file_of_another_environment_is_refused(repo: Path) -> None:
    path = repo / "aws" / "parameters" / "dev.json"
    config = json.loads(path.read_text("utf-8"))
    config["Parameters"]["EnvType"] = "prod"
    path.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(deploy.DeployError, match="must be 'dev'"):
        deploy.load_parameters("dev")


def test_params_command_hides_the_email(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert deploy.main(["params", "--env", "dev", "--unit", "security"]) == 0
    out = capsys.readouterr().out
    assert "SupportEmail=***" in out
    assert "owner@example.invalid" not in out


def test_params_command_prints_through_the_redaction_filter(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        deploy,
        "stack_parameters",
        lambda *_: [{"ParameterKey": "RoleArn", "ParameterValue": "arn:aws:iam::123456789012:role/x"}],
    )
    assert deploy.main(["params", "--env", "dev", "--unit", "security"]) == 0
    out = capsys.readouterr().out
    assert "123456789012" not in out
    assert "RoleArn=arn:aws:iam::<account>:role/<name>" in out


def test_unknown_unit_and_output_command(repo: Path, cli: FakeCli, capsys: pytest.CaptureFixture[str]) -> None:
    assert deploy.main(["output", "--env", "dev", "--unit", "nope", "--key", "K"]) == 1
    world = World(cli, {stack_name("security"): "CREATE_COMPLETE"})
    world.outputs[stack_name("security")] = {"K": "value"}
    assert deploy.main(["output", "--env", "dev", "--unit", "security", "--key", "K"]) == 0
    assert capsys.readouterr().out.strip().endswith("value")


def test_every_real_template_gets_a_value_for_each_parameter_it_declares(monkeypatch: pytest.MonkeyPatch) -> None:
    """With the values that live in GitHub, no parameter of the real templates is left without a value."""
    monkeypatch.setenv("SUPPORT_EMAIL", "owner@example.invalid")
    monkeypatch.setenv("CFN_PARAM_LoadBalancerDimension", "app/x/y")
    for name in ("Add", "Sub", "Mul", "Div", "History"):
        monkeypatch.setenv(f"CFN_PARAM_TargetGroup{name}", "targetgroup/x/y")
    for env in ("dev", "prod"):
        for entry in deploy.load_stacks(env):
            values = deploy.stack_parameters(env, REPO / entry["template"])
            assert {"EnvType", "RegionCode"} <= {p["ParameterKey"] for p in values}, (env, entry["unit"])


def test_the_deploy_needs_the_github_value_it_cannot_read_from_a_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SUPPORT_EMAIL", raising=False)
    with pytest.raises(deploy.DeployError, match="SupportEmail"):
        deploy.stack_parameters("dev", REPO / "aws" / "templates" / "security.yaml")


def test_the_sam_bucket_comes_from_the_environment_and_goes_to_package(repo: Path, cli: FakeCli) -> None:
    World(cli)
    deploy_one("rotation")
    package = cli.called("sam package")[0]
    assert package[package.index("--s3-bucket") + 1] == "bckt-test-artifacts"
    assert package[package.index("--s3-prefix") + 1] == f"{TAGS['repo-name']}/dev"
    assert package[package.index("--config-file") + 1] == str(repo / "aws" / "samconfig.toml")
    assert "resolve" not in " ".join(package)


@pytest.mark.parametrize("value", [None, "", "   "])
def test_an_unset_sam_bucket_fails_closed_before_any_sam_package(
    repo: Path, cli: FakeCli, monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    World(cli)
    if value is None:
        monkeypatch.delenv("SAM_ARTIFACT_BUCKET")
    else:
        monkeypatch.setenv("SAM_ARTIFACT_BUCKET", value)
    with pytest.raises(deploy.DeployError, match=r"/addons/org/sam-artifacts/bucket-name"):
        deploy_one("rotation")
    assert not cli.called("sam package")


# --------------------------------------------------------------------------- destroy
def bucket(physical: str) -> dict[str, Any]:
    return {"ResourceType": "AWS::S3::Bucket", "LogicalResourceId": "Ingest", "PhysicalResourceId": physical}


def repository(physical: str) -> dict[str, Any]:
    return {
        "ResourceType": "AWS::ECR::Repository",
        "LogicalResourceId": "Repo",
        "PhysicalResourceId": physical,
    }


@pytest.fixture
def scripts_run(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    """The scripts of scripts/ that the destroy starts (the registry wait and removal), with their exit code 0."""
    calls: list[tuple[str, ...]] = []

    def fake(name: str, *arguments: str) -> int:
        calls.append((name, *arguments))
        return 0

    monkeypatch.setattr(deploy, "run_script", fake)
    return calls


def deployed_world(cli: FakeCli) -> World:
    names = ["security", "network", "rotation"]
    world = World(cli, {stack_name(n): "CREATE_COMPLETE" for n in names})
    world.resources[stack_name("security")] = [
        bucket("bckt-useast2-oecalc-eks-ingest-123-dev"),
        repository("ecr-useast2-oecalc-eks-dev"),
    ]
    world.templates[stack_name("security")] = {"Resources": {"Repo": {"DeletionPolicy": "Retain"}}}
    world.protected.add(stack_name("network"))
    emptied = {"bucket": False, "repository": False}

    def list_versions(_args: list[str]) -> dict[str, Any]:
        if emptied["bucket"]:
            return {}
        return {
            "Versions": [{"Key": "a", "VersionId": "1"}],
            "DeleteMarkers": [{"Key": "b", "VersionId": "2"}],
        }

    def delete_objects(_args: list[str]) -> dict[str, Any]:
        emptied["bucket"] = True
        return {}

    def list_images(_args: list[str]) -> dict[str, Any]:
        return {"imageIds": [] if emptied["repository"] else [{"imageTag": "x"}]}

    def delete_images(_args: list[str]) -> Reply:
        emptied["repository"] = True
        return Reply()

    cli.on("s3api list-object-versions", list_versions)
    cli.on("s3api delete-objects", delete_objects)
    cli.on("ecr list-images", list_images)
    cli.on("ecr batch-delete-image", delete_images)
    return world


def test_destroy_plan_changes_nothing_and_lists_blockers(
    repo: Path, cli: FakeCli, scripts_run: list[tuple[str, ...]], capsys: pytest.CaptureFixture[str]
) -> None:
    deployed_world(cli)
    assert deploy.main(["destroy", "--env", "dev", "--mode", "plan"]) == 0
    out = capsys.readouterr().out
    assert "Stacks present (reverse deploy order): 3" in out
    assert "termination protection" in out
    assert "bucket bckt-useast2-oecalc-eks-ingest-123-dev is not empty" in out
    assert "repository ecr-useast2-oecalc-eks-dev holds images (emptied by destroy)" in out
    assert "Retained on delete: Repo (Retain)" in out
    assert not cli.called("cloudformation delete-stack")
    assert scripts_run == []


def test_destroy_waits_for_the_load_balancer_then_deregisters_then_deletes_in_reverse_order(
    repo: Path, cli: FakeCli, scripts_run: list[tuple[str, ...]], monkeypatch: pytest.MonkeyPatch
) -> None:
    world = deployed_world(cli)
    order: list[str] = []

    def record(name: str, *arguments: str) -> int:
        order.append(f"script:{arguments[0]}")
        scripts_run.append((name, *arguments))
        return 0

    monkeypatch.setattr(deploy, "run_script", record)
    real_delete = world.delete_stack

    def delete(args: list[str]) -> Reply:
        order.append(f"delete:{world.stack_of(args)}")
        return real_delete(args)

    cli.on("cloudformation delete-stack", delete)
    assert deploy.main(["destroy", "--env", "dev", "--mode", "destroy"]) == 0
    assert order == [
        "script:wait-gone",
        "script:deregister",
        *(f"delete:{stack_name(n)}" for n in ("rotation", "network", "security")),
    ]
    wait = scripts_run[0]
    assert wait[wait.index("--repo-name") + 1] == TAGS["repo-name"]
    assert wait[wait.index("--env") + 1] == "dev"
    assert scripts_run[1][scripts_run[1].index("--context") + 1] == "oecalc"
    assert world.protected == set()
    assert cli.called("s3api delete-objects") and cli.called("ecr batch-delete-image")
    assert world.statuses == {}


def test_a_load_balancer_that_stays_stops_the_destroy_before_any_stack_is_deleted(
    repo: Path, cli: FakeCli, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    deployed_world(cli)
    monkeypatch.setattr(deploy, "run_script", lambda name, *arguments: 1 if arguments[0] == "wait-gone" else 0)
    assert deploy.main(["destroy", "--env", "dev", "--mode", "destroy"]) == 1
    assert "still there" in capsys.readouterr().out
    assert not cli.called("cloudformation delete-stack")
    assert not cli.called("s3api delete-objects")


def test_a_failed_registration_removal_stops_the_destroy(
    repo: Path, cli: FakeCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    deployed_world(cli)
    monkeypatch.setattr(deploy, "run_script", lambda name, *arguments: 3 if arguments[0] == "deregister" else 0)
    assert deploy.main(["destroy", "--env", "dev", "--mode", "destroy"]) == 1
    assert not cli.called("cloudformation delete-stack")


def test_the_stack_list_of_this_repository_names_only_calculator_stacks() -> None:
    for env in ("dev", "prod"):
        entries = deploy.load_stacks(env)
        assert entries
        for entry in entries:
            assert entry["stack"] == stack_name(entry["unit"], env)
            assert "platform" not in entry["stack"]


def test_destroy_plan_and_destroy_list_only_calculator_stacks_even_when_platform_stacks_exist(
    repo: Path, cli: FakeCli, scripts_run: list[tuple[str, ...]], capsys: pytest.CaptureFixture[str]
) -> None:
    """The platform stacks of the same account and environment exist; the destroy neither lists nor deletes them."""
    platform = [f"stk-useast2-platform-{unit}-dev" for unit in ("network", "cluster", "argocd", "apps", "security")]
    world = deployed_world(cli)
    world.statuses.update({name: "CREATE_COMPLETE" for name in platform})
    assert deploy.main(["destroy", "--env", "dev", "--mode", "plan"]) == 0
    plan = capsys.readouterr().out
    assert all(name not in plan for name in platform)
    assert "stk-useast2-oecalc-eks-network-dev" in plan
    assert deploy.main(["destroy", "--env", "dev", "--mode", "destroy"]) == 0
    deleted = [world.stack_of(c) for c in cli.called("cloudformation delete-stack")]
    assert deleted == [stack_name(n) for n in ("rotation", "network", "security")]
    assert all(name in world.statuses for name in platform)
    described = {world.stack_of(c) for c in cli.called("cloudformation describe-stacks")}
    assert all(name.startswith("stk-useast2-oecalc-eks-") for name in described)


def test_the_real_destroy_reads_no_stack_outside_this_repository(
    cli: FakeCli, scripts_run: list[tuple[str, ...]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the real stacks.json: every stack the destroy asks about is a calculator stack of the file."""
    world = World(cli)
    assert deploy.main(["destroy", "--env", "dev", "--mode", "plan"]) == 0
    expected = {entry["stack"] for entry in deploy.load_stacks("dev")}
    described = {world.stack_of(c) for c in cli.called("cloudformation describe-stacks")}
    assert described == expected
    assert all(name.startswith("stk-useast2-oecalc-eks-") for name in described)


def test_destroy_skips_emptying_repositories_with_empty_on_delete(
    repo: Path, cli: FakeCli, scripts_run: list[tuple[str, ...]]
) -> None:
    world = deployed_world(cli)
    world.templates[stack_name("security")] = {"Resources": {"Repo": {"Properties": {"EmptyOnDelete": True}}}}
    assert deploy.main(["destroy", "--env", "dev", "--mode", "destroy"]) == 0
    assert not cli.called("ecr batch-delete-image")


def test_destroy_with_nothing_deployed_ends_green(
    repo: Path, cli: FakeCli, scripts_run: list[tuple[str, ...]], capsys: pytest.CaptureFixture[str]
) -> None:
    World(cli)
    assert deploy.main(["destroy", "--env", "dev", "--mode", "destroy"]) == 0
    assert "Nothing is deployed" in capsys.readouterr().out
    assert not cli.called("cloudformation delete-stack")


def test_destroy_stops_on_delete_failed_and_shows_the_events(
    repo: Path, cli: FakeCli, scripts_run: list[tuple[str, ...]], capsys: pytest.CaptureFixture[str]
) -> None:
    world = deployed_world(cli)
    world.delete_fails.add(stack_name("network"))
    assert deploy.main(["destroy", "--env", "dev", "--mode", "destroy"]) == 1
    out = capsys.readouterr().out
    assert "Vpc DELETE_FAILED: has dependencies" in out
    assert "ended in DELETE_FAILED" in out
    deleted = [world.stack_of(c) for c in cli.called("cloudformation delete-stack")]
    assert stack_name("security") not in deleted


def test_destroy_refuses_to_empty_a_bucket_of_another_project(
    repo: Path, cli: FakeCli, scripts_run: list[tuple[str, ...]]
) -> None:
    world = deployed_world(cli)
    world.resources[stack_name("security")] = [bucket("bckt-useast2-oecalc-ecs-ingest-123-dev")]
    assert deploy.main(["destroy", "--env", "dev", "--mode", "destroy"]) == 1
    assert not cli.called("s3api delete-objects")


def test_destroy_is_for_dev_only(repo: Path) -> None:
    with pytest.raises(deploy.DeployError, match="only supported for dev"):
        deploy.command_destroy(type("A", (), {"env": "prod", "mode": "destroy"})())


def test_empty_bucket_stops_on_delete_errors(cli: FakeCli) -> None:
    cli.on("s3api list-object-versions", {"Versions": [{"Key": "a.csv", "VersionId": "v1"}]})
    cli.on("s3api delete-objects", {"Errors": [{"Key": "a.csv", "Code": "AccessDenied", "Message": "denied"}]})
    with pytest.raises(deploy.DeployError, match="AccessDenied"):
        deploy.empty_bucket("b")


def test_empty_bucket_returns_zero_when_the_bucket_is_gone(cli: FakeCli) -> None:
    cli.on("s3api list-object-versions", Reply(returncode=255, stderr="NoSuchBucket"))
    assert deploy.empty_bucket("b") == 0


PROXY_LOG_GROUP = "/aws/rds/proxy/rdsp-useast2-oecalc-eks-dev"


def test_destroy_removes_the_proxy_log_group_after_the_stacks(
    repo: Path, cli: FakeCli, scripts_run: list[tuple[str, ...]], capsys: pytest.CaptureFixture[str]
) -> None:
    world = deployed_world(cli)
    world.log_groups = [PROXY_LOG_GROUP]
    assert deploy.main(["destroy", "--env", "dev", "--mode", "destroy"]) == 0
    assert world.log_groups == []
    order = [c[1:3] for c in cli.calls if c[0] == "aws"]
    assert order.index(["logs", "delete-log-group"]) > max(
        i for i, c in enumerate(order) if c == ["cloudformation", "delete-stack"]
    )
    assert f"Log group {PROXY_LOG_GROUP}: deleted" in capsys.readouterr().out


def test_destroy_deletes_only_the_exact_log_group_name(
    repo: Path, cli: FakeCli, scripts_run: list[tuple[str, ...]]
) -> None:
    world = World(cli)
    world.log_groups = [PROXY_LOG_GROUP + "-old", "/aws/rds/proxy/rdsp-useast2-oecalc-eks-prod"]
    assert deploy.main(["destroy", "--env", "dev", "--mode", "destroy"]) == 0
    assert not cli.called("logs delete-log-group")
    assert len(world.log_groups) == 2


def test_destroy_cleans_the_residue_even_when_no_stack_is_left(
    repo: Path, cli: FakeCli, scripts_run: list[tuple[str, ...]]
) -> None:
    world = World(cli)
    world.log_groups = [PROXY_LOG_GROUP]
    assert deploy.main(["destroy", "--env", "dev", "--mode", "destroy"]) == 0
    assert world.log_groups == []


def test_destroy_plan_never_deletes_the_log_group(repo: Path, cli: FakeCli, scripts_run: list[tuple[str, ...]]) -> None:
    world = deployed_world(cli)
    world.log_groups = [PROXY_LOG_GROUP]
    assert deploy.main(["destroy", "--env", "dev", "--mode", "plan"]) == 0
    assert world.log_groups == [PROXY_LOG_GROUP]


def test_run_script_starts_the_named_script_with_this_interpreter(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def fake_run(command: list[str], **_kwargs: Any) -> Any:
        seen.append(command)
        return type("Done", (), {"returncode": 7})()

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert deploy.run_script("backend_registry.py", "deregister", "--env", "dev") == 7
    assert seen[0][0] == sys.executable
    assert seen[0][1].endswith("scripts/backend_registry.py") or seen[0][1].endswith("scripts\\backend_registry.py")
    assert seen[0][2:] == ["deregister", "--env", "dev"]


# --------------------------------------------------------------------------- summaries
def test_summary_lists_outputs_and_the_shared_resources_step() -> None:
    lines = deploy.summary_lines("dev", {"stk-a": {"B": "2", "A": "1"}})
    assert lines.index("  - A: 1") < lines.index("  - B: 2")
    assert any("shared-resources" in line for line in lines)


def test_step_summary_file_is_appended(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = repo / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(target))
    deploy.write_step_summary(["one", "two"])
    assert target.read_text("utf-8") == "one\ntwo\n"


def test_command_failure_message_is_short(cli: FakeCli) -> None:
    cli.on("boom", Reply(returncode=1, stderr="x" * 5000))
    with pytest.raises(deploy.DeployError) as raised:
        deploy.run(["aws", "boom"])
    assert len(str(raised.value)) < 2100


def test_step_summary_redacts_account_ids(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(target))
    deploy.write_step_summary(["key arn:aws:kms:us-east-2:123456789012:key/abc", "bucket bckt-x-123456789012-dev"])
    text = target.read_text(encoding="utf-8")
    assert "123456789012" not in text
    assert "arn:aws:kms:us-east-2:<account>:key/<name>" in text


def test_deploy_summary_printed_to_the_log_is_redacted(capsys: pytest.CaptureFixture[str]) -> None:
    deploy.print_redacted(["- role arn:aws:iam::123456789012:role/example"])
    out = capsys.readouterr().out
    assert "123456789012" not in out
    assert "role arn:aws:iam::<account>:role/<name>" in out


# --------------------------------------------------------------------------- dry run (entry gate of prod)
def test_dry_run_checks_every_change_set_and_executes_nothing(repo: Path, cli: FakeCli) -> None:
    world = World(cli, {stack_name("security", "prod"): "CREATE_COMPLETE"})
    assert deploy.main(deploy_args("prod", "--dry-run")) == 0
    assert len(cli.called("cloudformation create-change-set")) == 3
    assert not cli.called("cloudformation execute-change-set")
    assert not cli.called("cloudformation update-termination-protection")
    assert len(cli.called("cloudformation delete-change-set")) == 3
    assert world.statuses == {stack_name("security", "prod"): "CREATE_COMPLETE"}


def test_dry_run_still_stops_on_a_removal_or_replacement(
    repo: Path, cli: FakeCli, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(cli, {stack_name("security", "prod"): "CREATE_COMPLETE"})
    world.change_set = {"Status": "CREATE_COMPLETE", "Changes": [change("Modify", "AWS::RDS::DBInstance", "True")]}
    assert deploy.main(deploy_args("prod", "--dry-run")) == 1
    assert "replaces X (AWS::RDS::DBInstance)" in capsys.readouterr().out
    assert not cli.called("cloudformation execute-change-set")
    assert cli.called("cloudformation delete-change-set")


def test_dry_run_of_a_new_environment_leaves_no_empty_stacks_and_tolerates_dependent_failures(
    repo: Path, cli: FakeCli, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(cli)

    def create(args: list[str]) -> Reply:
        stack = world.stack_of(args)
        world.statuses[stack] = "REVIEW_IN_PROGRESS"
        if "network" in stack:
            world.change_set = {"Status": "FAILED", "StatusReason": "parameter /oecalc-eks/prod/x does not exist"}
        return world.create_change_set(args)

    cli.on("cloudformation create-change-set", create)
    assert deploy.main(deploy_args("prod", "--dry-run")) == 0
    out = capsys.readouterr().out
    assert "network-prod: not evaluated in the dry run" in out
    assert world.statuses == {}  # the REVIEW_IN_PROGRESS stacks were deleted
    assert not cli.called("cloudformation execute-change-set")


def test_dry_run_fails_when_the_first_stack_cannot_be_evaluated(repo: Path, cli: FakeCli) -> None:
    world = World(cli, {stack_name("security", "prod"): "CREATE_COMPLETE"})
    world.change_set = {"Status": "FAILED", "StatusReason": "Template format error"}
    assert deploy.main(deploy_args("prod", "--dry-run")) == 1


def test_dry_run_refuses_a_rolled_back_stack_without_deleting_it(repo: Path, cli: FakeCli) -> None:
    World(cli, {stack_name("security", "prod"): "ROLLBACK_COMPLETE"})
    assert deploy.main(deploy_args("prod", "--dry-run")) == 1
    assert not cli.called("cloudformation delete-stack")


# --------------------------------------------------------------------------- review fixes
def _dry_run_with_a_new_first_stack(cli: FakeCli, failure: dict[str, Any] | None, refuse: bool) -> int:
    """Dry run of prod where the security stack exists, `network` is new and a later change set misbehaves."""
    world = World(cli)

    def create(args: list[str]) -> Reply:
        stack = world.stack_of(args)
        world.statuses[stack] = "REVIEW_IN_PROGRESS"
        if "network" in stack and failure is not None:
            world.change_set = failure
        elif refuse and "network" not in stack:
            world.change_set = {"Status": "CREATE_COMPLETE", "Changes": [change("Remove", "AWS::KMS::Key")]}
        else:
            world.change_set = {"Status": "CREATE_COMPLETE", "Changes": [change("Add", "AWS::SNS::Topic")]}
        return world.create_change_set(args)

    cli.on("cloudformation create-change-set", create)
    return deploy.main(deploy_args("prod", "--dry-run"))


def test_dry_run_does_not_tolerate_a_template_error_after_a_new_stack(repo: Path, cli: FakeCli) -> None:
    failure = {"Status": "FAILED", "StatusReason": "Template format error: unresolved tag"}
    assert _dry_run_with_a_new_first_stack(cli, failure, refuse=False) == 1


def test_dry_run_tolerates_a_missing_export_after_a_new_stack(repo: Path, cli: FakeCli) -> None:
    failure = {"Status": "FAILED", "StatusReason": "No export named oecalc-x found"}
    assert _dry_run_with_a_new_first_stack(cli, failure, refuse=False) == 0


def test_a_contract_refusal_is_a_typed_error_that_the_dry_run_never_tolerates(repo: Path, cli: FakeCli) -> None:
    assert issubclass(deploy.ContractRefused, deploy.DeployError)
    assert _dry_run_with_a_new_first_stack(cli, None, refuse=True) == 1


def test_a_contract_refusal_does_not_depend_on_the_wording_of_the_message(
    repo: Path, cli: FakeCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_page: dict[str, Any], _env: str) -> None:
        raise deploy.ContractRefused("reworded")

    monkeypatch.setattr(deploy, "contract_check_change_set", refuse)
    World(cli, {stack_name("security", "prod"): "CREATE_COMPLETE"})
    assert deploy.main(deploy_args("prod", "--dry-run")) == 1


def test_bucket_and_repository_reads_treat_only_a_missing_resource_as_empty(cli: FakeCli) -> None:
    cli.on("s3api list-object-versions", Reply(returncode=254, stderr="An error occurred (NoSuchBucket)"))
    cli.on("ecr list-images", Reply(returncode=254, stderr="RepositoryNotFoundException"))
    assert deploy.bucket_has_objects("b") is False
    assert deploy.repository_has_images("r") is False
    assert deploy.empty_repository("r") == 0


def test_an_access_denied_read_is_an_error_not_an_empty_bucket_or_repository(cli: FakeCli) -> None:
    denied = Reply(returncode=254, stderr="An error occurred (AccessDenied) when calling ListObjectVersions")
    cli.on("s3api list-object-versions", denied)
    cli.on("ecr list-images", Reply(returncode=254, stderr="An error occurred (AccessDeniedException)"))
    reads: list[tuple[Callable[[str], object], str]] = [
        (deploy.empty_bucket, "b"),
        (deploy.bucket_has_objects, "b"),
        (deploy.repository_has_images, "r"),
        (deploy.empty_repository, "r"),
    ]
    for read, name in reads:
        with pytest.raises(deploy.DeployError, match="Access"):
            read(name)


def test_wait_change_set_gives_up_after_its_deadline(cli: FakeCli, monkeypatch: pytest.MonkeyPatch) -> None:
    cli.on("cloudformation describe-change-set", {"Status": "CREATE_PENDING"})
    clock = iter(range(0, 10**6, deploy.CHANGE_SET_TIMEOUT_SECONDS // 2))
    monkeypatch.setattr(time, "monotonic", lambda: float(next(clock)))
    with pytest.raises(deploy.DeployError, match="timed out waiting for the change set"):
        deploy.wait_change_set("s", "c")


def test_a_command_that_hangs_is_stopped_with_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def hang(command: list[str], **kwargs: Any) -> None:
        assert kwargs["timeout"] > 0
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", hang)
    with pytest.raises(deploy.DeployError, match="timed out"):
        deploy.run(["aws", "cloudformation", "describe-stacks"])


def test_the_terraform_destroy_removes_only_the_proxy_log_group(repo: Path, cli: FakeCli) -> None:
    world = World(cli)
    others = [PROXY_LOG_GROUP + "-old", "/aws/rds/proxy/rdsp-useast2-oecalc-eks-prod"]
    world.log_groups = [PROXY_LOG_GROUP, *others]
    command = ["remove-proxy-log-group", "--env", "dev"]
    assert deploy.main(command) == 0 and world.log_groups == others
    assert deploy.main(command) == 0 and world.log_groups == others  # an absent group is not an error
    assert len(cli.called("logs delete-log-group")) == 1
    assert not cli.called("cloudformation delete-stack")
    with pytest.raises(SystemExit):
        deploy.main(["remove-proxy-log-group", "--env", "prod"])


# --------------------------------------------------------------------------- the two data stores (spec 005)
UNITS_THROUGH_STORAGE = ["security", "network", "registry", "database", "rotation", "identity", "storage"]
KEY_ARN = "history-key-arn"


def deployed_dev(cli: FakeCli, *units: str, removed: bool = False) -> World:
    world = World(cli, {stack_name(unit): "UPDATE_COMPLETE" for unit in units})
    world.outputs[stack_name("history")] = {"KeyArn": KEY_ARN, "TableName": "tb"}  # seen once the stack exists
    if removed:
        world.parameters[stack_name("database")] = {"PostgresPresent": "false"}
    return world


def sent(world: World, unit: str, parameter: str) -> str | None:
    (created,) = [c for c in world.created if c["stack"] == stack_name(unit)]
    values = {p["ParameterKey"]: p.get("ParameterValue") for p in created["parameters"]}
    return values.get(parameter)


def units_of(world: World) -> list[str]:
    return [c["stack"].removeprefix("stk-useast2-oecalc-eks-").removesuffix("-dev") for c in world.created]


@pytest.fixture
def real_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    """The templates and parameter files of this repository; only AWS and SAM are faked."""
    monkeypatch.setenv("SUPPORT_EMAIL", "owner@example.invalid")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)


@pytest.mark.parametrize(
    ("store", "live", "removed", "units", "postgres", "history"),
    [
        (None, UNITS_THROUGH_STORAGE, False, UNITS_THROUGH_STORAGE, "true", "false"),
        ("dynamodb", UNITS_THROUGH_STORAGE, False,
         ["security", "network", "registry", "history", "database", "identity", "storage"], "true", "true"),
        ("dynamodb", ["database", "history"], True,
         ["security", "network", "registry", "history", "database", "identity", "storage"], "false", "true"),
        ("postgres", ["database", "history"], True, UNITS_THROUGH_STORAGE, "true", "true"),
    ],
)  # fmt: skip
def test_each_store_deploys_its_stacks_and_never_takes_postgres_away_by_itself(
    cli: FakeCli, real_repo: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    store: str | None, live: list[str], removed: bool, units: list[str], postgres: str, history: str,
) -> None:  # fmt: skip
    if store:
        monkeypatch.setenv("DATA_STORE", store)
    world = deployed_dev(cli, *live, removed=removed)
    world.log_groups = ["/aws/rds/proxy/rdsp-useast2-oecalc-eks-dev"]
    assert deploy.main(deploy_args("dev", "--through", "storage")) == 0
    assert units_of(world) == units
    for unit in ("database", "identity", "storage"):
        assert sent(world, unit, "PostgresPresent") == postgres, unit
    assert sent(world, "identity", "HistoryTablePresent") == history
    assert sent(world, "identity", "HistoryKeyArn") == (KEY_ARN if history == "true" else None)
    # only the return to PostgreSQL frees the name of the proxy log group (review finding M3)
    assert bool(cli.called("logs delete-log-group")) is (removed and store == "postgres")
    out = capsys.readouterr().out
    assert f"Data store of this run: {store or 'postgres'}" in out and "only after `register-app`" in out


def test_review_only_after_the_removal_skips_rotation(
    cli: FakeCli, real_repo: None, capsys: pytest.CaptureFixture[str]
) -> None:
    world = deployed_dev(cli, *[u for u in UNITS_THROUGH_STORAGE if u != "rotation"], removed=True)
    assert deploy.main(deploy_args("dev", "--through", "storage", "--dry-run")) == 0
    out = capsys.readouterr().out
    assert "rotation" not in units_of(world) and "not evaluated: PostgreSQL does not exist yet" in out


def test_a_failed_create_counts_as_no_stack_and_a_failed_update_stops(cli: FakeCli, real_repo: None) -> None:
    World(cli, {stack_name("database"): "ROLLBACK_COMPLETE", stack_name("history"): "ROLLBACK_COMPLETE"})
    declared: dict[str, str | None] = {"PostgresPresent": "true", "HistoryTablePresent": "false"}
    assert deploy.store_parameters("dev", declared, "dynamodb", True)["PostgresPresent"] == "false"
    assert deploy.store_parameters("dev", declared, "postgres", False)["HistoryTablePresent"] == "false"
    World(cli, {stack_name("database"): "UPDATE_ROLLBACK_FAILED"})
    with pytest.raises(deploy.DeployError, match="investigate"):
        deploy.store_parameters("dev", declared, "dynamodb", False)


def test_prod_and_unknown_stores_are_refused_and_prod_reads_nothing_more(
    cli: FakeCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert deploy.store_parameters("prod", {"PostgresPresent": None}, "postgres", False) == {} and not cli.calls
    for env, value in (("prod", "dynamodb"), ("dev", "mysql")):
        monkeypatch.setenv("DATA_STORE", value)
        with pytest.raises(deploy.DeployError, match="DATA_STORE"):
            deploy.data_store(env)


class Removal:
    """A dev that runs on DynamoDB with PostgreSQL still alive."""

    def __init__(self, cli: FakeCli, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("DATA_STORE", "dynamodb")
        self.world = deployed_dev(cli, *UNITS_THROUGH_STORAGE, "history", "proxytarget", "alarms")
        self.world.parameters[stack_name("identity")] = {"HistoryTablePresent": "true"}
        self.world.parameters[stack_name("alarms")] = dict.fromkeys(
            ["LoadBalancerDimension", *(f"TargetGroup{name}" for name in ("Add", "Sub", "Mul", "Div", "History"))], "x"
        )
        self.connections: list[float] | None = [0.0] * 15
        self.left: set[str] = set()
        cli.on("rds describe-db-proxies", self.proxies)
        cli.on("cloudwatch get-metric-statistics", lambda _a: {
            "Datapoints": [{"Maximum": value} for value in self.connections or []]})  # fmt: skip
        for command in deploy.POSTGRES_RESOURCES:
            if "describe-db-proxies" not in command[0]:
                cli.on(command[0].rsplit(" ", 1)[0], self.gone)
        cli.on("cloudformation describe-change-set", self.change_set)
        self.targets: Reply = Reply({"Targets": [{"RdsResourceId": "db"}]})
        cli.on("rds describe-db-proxy-targets", lambda _a: self.targets)
        self.extra: list[dict[str, Any]] = []

    def proxies(self, _args: list[str]) -> Reply:
        updated = any(c["stack"] == stack_name("database") for c in self.world.created)  # which removes the proxy
        if self.connections is not None and not updated:
            return Reply({})
        return Reply(returncode=254, stderr="DBProxyNotFoundFault")

    def gone(self, args: list[str]) -> Reply:
        return Reply({}) if args[2] in self.left else Reply(returncode=254, stderr="SomethingNotFound NoSuchEntity")

    def change_set(self, args: list[str]) -> dict[str, Any]:
        unit = self.world.last_stack.removeprefix("stk-useast2-oecalc-eks-").removesuffix("-dev")
        lists = json.loads(deploy.STACKS_FILE.read_text("utf-8"))["postgresOnly"]
        changes = [
            {"ResourceChange": {"Action": action, "LogicalResourceId": name, "ResourceType": "AWS::X::Y",
                                "Replacement": "False"}}
            for action, key in (("Remove", "remove"), ("Modify", "modify"))
            for name in lists[key][unit]
        ]  # fmt: skip
        return {"Status": "CREATE_COMPLETE", "Changes": changes + self.extra}


def remove(*extra: str, confirmed: str = "true") -> int:
    command = ["remove-postgres", "--env", "dev", "--mode", "destroy", "--store-test-passed", confirmed]
    return deploy.main([*command, *extra])


def test_the_removal_runs_the_steps_of_the_design_in_order_and_a_rerun_without_proxy_ends_well(
    cli: FakeCli, real_repo: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    removal = Removal(cli, monkeypatch)
    assert deploy.main(["remove-postgres", "--env", "dev", "--mode", "plan"]) == 0 and not removal.world.created
    assert remove() == 0
    assert units_of(removal.world) == ["alarms", "identity", "storage", "database"]
    deleted = [c[c.index("--stack-name") + 1] for c in cli.called("cloudformation delete-stack")]
    assert deleted == [stack_name("proxytarget"), stack_name("rotation")]
    alarms = removal.world.created[0]["parameters"]
    assert {"ParameterKey": "LoadBalancerDimension", "UsePreviousValue": True} in alarms
    assert sent(removal.world, "database", "PostgresPresent") == "false"
    removal.connections = None
    removal.world.created.clear()
    assert remove("--stage", "consumers") == 0 and remove("--stage", "database") == 0


@pytest.mark.parametrize(
    ("reason", "why"),
    [("store", "DATA_STORE"), ("test", "store test"), ("clients", "clients"), ("few", "too little data"),
     ("outside", "not in the removal list"), ("table", "history table"), ("survivor", "still there")],
)  # fmt: skip
def test_the_removal_refuses_or_fails(
    cli: FakeCli, real_repo: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    reason: str, why: str,
) -> None:  # fmt: skip
    removal = Removal(cli, monkeypatch)
    if reason == "store":
        monkeypatch.setenv("DATA_STORE", "postgres")
    removal.connections = {"clients": [0.0] * 14 + [5.0], "few": [0.0] * 9}.get(reason, [0.0] * 15)
    if reason == "outside":
        removal.extra = [change("Remove", "AWS::DynamoDB::Table")]
    if reason == "table":
        removal.world.parameters[stack_name("identity")] = {}
    if reason == "survivor":
        removal.left = {"describe-db-parameter-groups"}
    assert remove(confirmed="false" if reason == "test" else "true") == 1
    assert why in capsys.readouterr().out
    if reason != "survivor":
        assert not cli.called("cloudformation execute-change-set") and not cli.called("cloudformation delete-stack")


def test_a_rerun_after_the_proxy_target_is_gone_needs_no_metric(
    cli: FakeCli, real_repo: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    removal = Removal(cli, monkeypatch)
    removal.connections = []  # a proxy without targets publishes nothing
    removal.targets = Reply({"Targets": []})
    assert remove("--stage", "consumers") == 0


def test_an_unreadable_target_list_never_opens_the_connection_gate(
    cli: FakeCli, real_repo: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    removal = Removal(cli, monkeypatch)
    removal.targets = Reply(returncode=254, stderr="DBProxyTargetGroupNotFoundFault")
    assert remove() == 1 and not removal.world.created and not cli.called("cloudformation delete-stack")


def test_a_failed_delete_of_a_postgres_stack_is_deleted_again(
    cli: FakeCli, real_repo: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    removal = Removal(cli, monkeypatch)
    removal.world.statuses[stack_name("rotation")] = "DELETE_FAILED"
    assert remove("--stage", "consumers") == 0 and stack_name("rotation") not in removal.world.statuses
