"""Template tests of the calculator security, network and registry stacks (YAML load, no AWS).

Originally milestone 1 of spec 002; the tests of the platform parts (platform keys, VPC, subnets, node, build and
bastion groups, flow logs) moved to the platform repository with those resources.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
TEMPLATES = REPO / "aws" / "templates"

# Frozen on purpose: a security group description is replacement-forcing. If this test fails, the edit
# would replace the group (and everything attached to it). Do not "fix" the test; revert the template.
FROZEN_SG_DESCRIPTIONS = {
    "DatabaseSecurityGroup": "PostgreSQL: database port only from the proxy, the nodes and the rotation function",
    "ProxySecurityGroup": "RDS Proxy: database port from the nodes, egress to the database only",
    "RotationSecurityGroup": "Rotation function: no ingress, egress 443 and the database",
}


def load_cfn(name: str) -> dict[str, Any]:
    """Load a CloudFormation YAML file; intrinsic short forms become {"Fn::X": value} like in JSON."""

    class Loader(yaml.SafeLoader):
        pass

    def construct(loader: yaml.SafeLoader, tag_suffix: str, node: yaml.Node) -> Any:
        if isinstance(node, yaml.ScalarNode):
            value: Any = loader.construct_scalar(node)
            if tag_suffix == "GetAtt":
                value = value.split(".", 1)
        elif isinstance(node, yaml.SequenceNode):
            value = loader.construct_sequence(node, deep=True)
        elif isinstance(node, yaml.MappingNode):
            value = loader.construct_mapping(node, deep=True)
        else:
            raise TypeError(f"unsupported YAML node for !{tag_suffix}")
        key = "Ref" if tag_suffix == "Ref" else f"Fn::{tag_suffix}"
        return {key: value}

    Loader.add_multi_constructor("!", construct)
    template: dict[str, Any] = yaml.load((TEMPLATES / name).read_text(encoding="utf-8"), Loader=Loader)  # noqa: S506
    return template


def resources_of(template: dict[str, Any], resource_type: str) -> dict[str, dict[str, Any]]:
    return {k: v for k, v in template["Resources"].items() if v["Type"] == resource_type}


def as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


# ---------------------------------------------------------------- security (task 1.2)


@pytest.fixture(scope="module")
def security() -> dict[str, Any]:
    return load_cfn("security.yaml")


def test_the_key_rotates_and_is_enabled(security: dict[str, Any]) -> None:
    keys = resources_of(security, "AWS::KMS::Key")
    # one copy per environment (the secrets key of the cluster belongs to the platform)
    assert list(keys) == ["DataKey", "DataKeyProd"]
    for key in keys.values():
        assert key["Properties"]["EnableKeyRotation"] is True
        assert key["Properties"]["Enabled"] is True
        assert key["Properties"]["PendingWindowInDays"] == {"Ref": "KmsDeletionWindowDays"}


def test_the_alias_follows_the_naming_convention(security: dict[str, Any]) -> None:
    aliases = {k: v["Properties"]["AliasName"]["Fn::Sub"] for k, v in resources_of(security, "AWS::KMS::Alias").items()}
    assert aliases == {"DataKeyAlias": "alias/kms-${RegionCode}-${Context}-eks-${EnvType}"}


def test_key_policy_has_the_kms06_administration_statement(security: dict[str, Any]) -> None:
    required = {
        "kms:Describe*", "kms:PutKeyPolicy", "kms:Create*", "kms:Update*", "kms:Enable*", "kms:RevokeGrant",
        "kms:List*", "kms:Disable*", "kms:Get*", "kms:Delete*", "kms:ScheduleKeyDeletion",
        "kms:CancelKeyDeletion", "kms:TagResource", "kms:UntagResource", "kms:RetireGrant",
    }  # fmt: skip
    for key in resources_of(security, "AWS::KMS::Key").values():
        statements = {s["Sid"]: s for s in key["Properties"]["KeyPolicy"]["Statement"] if "Fn::If" not in s}
        admin = statements["KeyAdministration"]
        assert required <= set(admin["Action"])
        assert not any(a.startswith(("kms:Encrypt", "kms:Decrypt", "kms:GenerateDataKey")) for a in admin["Action"])
        assert "role/${KeyAdminRoleName}" in admin["Principal"]["AWS"]["Fn::Sub"]
        assert statements["EnableIamPolicies"]["Principal"]["AWS"]["Fn::Sub"].endswith(":root")


def documents(template: dict[str, Any]) -> list[dict[str, Any]]:
    docs = [k["Properties"]["KeyPolicy"] for k in resources_of(template, "AWS::KMS::Key").values()]
    for doc in docs:  # a statement wrapped in Fn::If counts as the statement of its true branch
        doc["Statement"] = [s["Fn::If"][1] if "Fn::If" in s else s for s in doc["Statement"]]
    docs += [t["Properties"]["PolicyDocument"] for t in resources_of(template, "AWS::SNS::TopicPolicy").values()]
    return docs


def test_no_wildcard_principal_without_conditions(security: dict[str, Any]) -> None:
    for doc in documents(security):
        for statement in doc["Statement"]:
            principal = statement["Principal"]
            wildcard = principal == "*" or principal.get("AWS") == "*"
            assert not wildcard or "Condition" in statement, statement.get("Sid")
            assert not (wildcard and statement["Effect"] == "Allow"), statement.get("Sid")


def test_alerts_topic_is_encrypted_with_the_data_key_and_has_tls_deny(security: dict[str, Any]) -> None:
    topic = resources_of(security, "AWS::SNS::Topic")["AlertsTopic"]["Properties"]
    assert topic["KmsMasterKeyId"] == {"Ref": "DataKeyAlias"}
    statements = resources_of(security, "AWS::SNS::TopicPolicy")["AlertsTopicPolicy"]["Properties"]["PolicyDocument"]
    assert any(s["Effect"] == "Deny" and "aws:SecureTransport" in json.dumps(s) for s in statements["Statement"])
    subscription = resources_of(security, "AWS::SNS::Subscription")["AlertsEmailSubscription"]["Properties"]
    assert subscription["Protocol"] == "email"
    assert subscription["Endpoint"] == {"Ref": "SupportEmail"}


def test_security_outputs_are_not_exported_and_are_published_as_parameters(security: dict[str, Any]) -> None:
    assert set(security["Outputs"]) == {"DataKeyAlias", "DataKeyArn", "AlertsTopicArn"}
    assert not [name for name, output in security["Outputs"].items() if "Export" in output]
    published = {r["Properties"]["Name"]["Fn::Sub"] for r in resources_of(security, "AWS::SSM::Parameter").values()}
    assert published == {
        "/${Context}-eks/${EnvType}/security/data-key-alias",
        "/${Context}-eks/${EnvType}/security/data-key-arn",
        "/${Context}-eks/${EnvType}/security/alerts-topic-arn",
        "/${Context}-eks/${EnvType}/security/pods-log-group-name",
    }


def test_the_pods_log_group_has_its_name_retention_key_and_protection(security: dict[str, Any]) -> None:
    groups = resources_of(security, "AWS::Logs::LogGroup")
    assert list(groups) == ["PodsLogGroup", "PodsLogGroupProd"]
    for group in groups.values():
        assert group["Properties"] == {
            "LogGroupName": {"Fn::Sub": "lg-${RegionCode}-${Context}-eks-pods-${EnvType}"},
            "RetentionInDays": {"Ref": "LogRetentionDays"},
            "KmsKeyId": {"Fn::GetAtt": ["DataKeyArnParameter", "Value"]},
            "DeletionProtectionEnabled": {"Ref": "LogDeletionProtection"},
        }


# ---------------------------------------------------------------- network (task 1.3)


@pytest.fixture(scope="module")
def network() -> dict[str, Any]:
    return load_cfn("network.yaml")


def test_security_group_descriptions_are_unchanged(network: dict[str, Any]) -> None:
    groups = resources_of(network, "AWS::EC2::SecurityGroup")
    assert {k: v["Properties"]["GroupDescription"] for k, v in groups.items()} == FROZEN_SG_DESCRIPTIONS


def test_security_group_names_use_the_sgp_prefix(network: dict[str, Any]) -> None:
    for group in resources_of(network, "AWS::EC2::SecurityGroup").values():
        assert group["Properties"]["GroupName"]["Fn::Sub"].startswith("sgp-${RegionCode}-${Context}-eks-")


def ingress_rules(network: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    rules: list[tuple[str, dict[str, Any]]] = []
    for name, group in resources_of(network, "AWS::EC2::SecurityGroup").items():
        rules += [(name, r) for r in group["Properties"].get("SecurityGroupIngress", [])]
    rules += [(n, r["Properties"]) for n, r in resources_of(network, "AWS::EC2::SecurityGroupIngress").items()]
    return rules


def test_nothing_in_this_repository_listens_to_the_internet(network: dict[str, Any]) -> None:
    """The load balancer groups belong to the platform (contract 1.1.0); no rule here opens a port to the world."""
    open_rules = [(n, r) for n, r in ingress_rules(network) if r.get("CidrIp") == "0.0.0.0/0" or "CidrIpv6" in r]
    assert open_rules == []


def test_no_ssh_or_wide_ingress(network: dict[str, Any]) -> None:
    for name, rule in ingress_rules(network):
        assert rule["IpProtocol"] not in ("-1", "all"), name
        low, high = rule["FromPort"], rule["ToPort"]
        if isinstance(low, int) and isinstance(high, int):
            assert not (low <= 22 <= high), name
            assert high - low < 100, name


def test_every_rule_has_a_description(network: dict[str, Any]) -> None:
    for name, group in resources_of(network, "AWS::EC2::SecurityGroup").items():
        for rule in group["Properties"].get("SecurityGroupIngress", []) + group["Properties"]["SecurityGroupEgress"]:
            assert rule["Description"], name
    for kind in ("AWS::EC2::SecurityGroupIngress", "AWS::EC2::SecurityGroupEgress"):
        for name, rule in resources_of(network, kind).items():
            assert rule["Properties"]["Description"], name


def test_database_is_reachable_only_from_proxy_nodes_and_rotation(network: dict[str, Any]) -> None:
    sources = {
        r["Properties"]["SourceSecurityGroupId"]["Ref"]
        for r in resources_of(network, "AWS::EC2::SecurityGroupIngress").values()
        if r["Properties"]["GroupId"] == {"Ref": "DatabaseSecurityGroup"}
    }
    # the node group is the platform's: it arrives as a stack parameter (contract value), never as a group of this stack
    assert sources == {"ProxySecurityGroup", "NodeSecurityGroupId", "RotationSecurityGroup"}
    assert (
        "SecurityGroupIngress"
        not in resources_of(network, "AWS::EC2::SecurityGroup")["DatabaseSecurityGroup"]["Properties"]
    )


def test_network_outputs_are_not_exported_and_are_published_as_parameters(network: dict[str, Any]) -> None:
    assert set(network["Outputs"]) == {"DatabaseSecurityGroupId", "ProxySecurityGroupId", "RotationSecurityGroupId"}
    assert not [name for name, output in network["Outputs"].items() if "Export" in output]


# ---------------------------------------------------------------- registry (task 1.4)


@pytest.fixture(scope="module")
def registry() -> dict[str, Any]:
    return load_cfn("registry.yaml")


def test_repository_has_immutable_tags_scan_on_push_and_cmk(registry: dict[str, Any]) -> None:
    repositories = resources_of(registry, "AWS::ECR::Repository")
    assert list(repositories) == ["Repository"]
    props = repositories["Repository"]["Properties"]
    assert props["ImageTagMutability"] == "IMMUTABLE"
    assert props["ImageScanningConfiguration"]["ScanOnPush"] is True
    assert props["EncryptionConfiguration"]["EncryptionType"] == "KMS"
    assert props["RepositoryName"] == {"Fn::Sub": "ecr-${RegionCode}-${Context}-eks-${EnvType}"}
    assert props["EmptyOnDelete"] == {"Fn::If": ["EmptyOnDelete", True, False]}


def test_lifecycle_keeps_the_last_ten_images(registry: dict[str, Any]) -> None:
    text = resources_of(registry, "AWS::ECR::Repository")["Repository"]["Properties"]["LifecyclePolicy"][
        "LifecyclePolicyText"
    ]
    assert registry["Parameters"]["ImagesToKeep"]["Default"] == 10
    assert re.search(r'"countNumber":\$\{ImagesToKeep\}', text["Fn::Sub"])
    assert '"imageCountMoreThan"' in text["Fn::Sub"]


def test_repository_policy_is_pull_only_for_the_platform_node_role(registry: dict[str, Any]) -> None:
    policy = resources_of(registry, "AWS::ECR::Repository")["Repository"]["Properties"]["RepositoryPolicyText"]
    (statement,) = policy["Statement"]
    assert statement["Effect"] == "Allow" and statement["Principal"] != "*"
    assert all(
        a.startswith("ecr:") and not a.startswith(("ecr:Put", "ecr:Init", "ecr:Upload")) for a in statement["Action"]
    )
    roles = [r["Fn::Sub"] for r in as_list(statement["Condition"]["ArnEquals"]["aws:PrincipalArn"])]
    # the node role comes from the platform contract (cluster/node-role-name); the build project no longer pulls images
    assert roles == ["arn:${AWS::Partition}:iam::${AWS::AccountId}:role/${PlatformNodeRoleName}"]
