"""The parameter files hold every per-environment difference, so they must stay in step."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
MANDATORY_TAGS = {"team-owner", "project-name", "app-name", "repo-name", "env-type"}
PLATFORM_ONLY = {
    "VpcCidr", "EnableFlowLogs", "NatGatewayPerAz", "NatSchedulerEnabled", "NatOffSchedule", "NatOnSchedule",
    "NatTimeZone", "EnableBastion", "KubernetesVersion", "ServiceIpv4Cidr", "NodeMinSize", "NodeDesiredSize",
    "NodeMaxSize", "GitHubOrganization", "ConfigRepositoryName", "BaselineConnectionParameterName",
}  # fmt: skip


def load(env: str) -> dict[str, dict[str, str]]:
    path = REPO / "aws" / "parameters" / f"{env}.json"
    data: dict[str, dict[str, str]] = json.loads(path.read_text(encoding="utf-8"))
    return data


def test_dev_and_prod_have_the_same_keys() -> None:
    dev, prod = load("dev"), load("prod")
    assert set(dev["Parameters"]) == set(prod["Parameters"])
    assert set(dev["Tags"]) == set(prod["Tags"])


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_environment_identity_and_mandatory_tags(env: str) -> None:
    config = load(env)
    assert config["Parameters"]["EnvType"] == env
    assert config["Parameters"]["Context"] == "oecalc"
    assert config["Tags"]["env-type"] == env
    assert set(config["Tags"]) == MANDATORY_TAGS
    assert config["Tags"]["repo-name"] == "over-engineered-simple-calculator-k8s-version"


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_values_are_strings_and_hold_no_account_id_or_email(env: str) -> None:
    for key, value in load(env)["Parameters"].items():
        assert isinstance(value, str), key
        assert "@" not in value, key
        assert not (value.isdigit() and len(value) == 12), key  # the ELB log account is a GitHub variable


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_nothing_that_the_platform_owns_is_in_the_parameter_file(env: str) -> None:
    assert PLATFORM_ONLY.isdisjoint(load(env)["Parameters"])


def test_production_controls_are_on_and_dev_is_cheap() -> None:
    dev, prod = load("dev")["Parameters"], load("prod")["Parameters"]
    assert prod["KmsDeletionWindowDays"] == "30" and dev["KmsDeletionWindowDays"] == "7"
    assert prod["DbMultiAz"] == "true" and prod["DbDeletionProtection"] == "true"
    assert dev["DbMultiAz"] == "false" and dev["DbDeletionProtection"] == "false"
    assert int(prod["DbBackupRetentionDays"]) == 15 and int(dev["DbBackupRetentionDays"]) == 1
    assert prod["EnableDbLogExports"] == "true" and dev["EnableDbLogExports"] == "false"
    assert prod["ForceDestroyData"] == "false" and dev["ForceDestroyData"] == "true"
    assert int(prod["LogRetentionDays"]) == 90
    assert prod["LogDeletionProtection"] == "true" and dev["LogDeletionProtection"] == "false"
    assert "WafAclArn" not in prod and "WafAclArn" not in dev  # the ARN is read from SSM by name
    assert dev["WafAclParameterName"] == "" and prod["WafAclParameterName"].startswith("/")  # prod only


def test_stacks_list_has_the_agreed_order_and_names() -> None:
    stacks = json.loads((REPO / "aws" / "templates" / "stacks.json").read_text(encoding="utf-8"))
    order = ["security", "network", "registry", "database", "rotation", "identity", "storage", "proxytarget", "alarms"]
    for env, entries in stacks["environments"].items():
        assert [e["unit"] for e in entries] == order
        for entry in entries:
            assert entry["stack"] == f"stk-useast2-oecalc-eks-{entry['unit']}-{env}"
            assert entry["template"] == f"aws/templates/{entry['unit']}.yaml"


def test_samconfig_has_no_managed_bucket_setting() -> None:
    """The baseline artifacts bucket is passed with --s3-bucket; resolve_s3 would create a second bucket."""
    text = (REPO / "aws" / "samconfig.toml").read_text(encoding="utf-8")
    code = "\n".join(line.split("#", 1)[0] for line in text.splitlines())
    assert "resolve_s3" not in code
