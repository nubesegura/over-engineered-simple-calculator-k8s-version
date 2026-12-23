"""Workload identities (task M4.3, requirements 7.1 to 7.4): one Pod Identity role per workload, limited to the
resources of this application, no wildcard on secrets, buckets or keys, the node role carries nothing of the
application, namespace and service account names come from the contract or from one parameter."""

from __future__ import annotations

import re
from typing import Any

import pytest
from calc_cfn import (
    APP_CONTRACT_VALUES,
    APP_NAME,
    ENVIRONMENTS,
    OWN_PREFIX,
    default_statements,
    load_parameters,
    load_stacks,
    load_template,
    template_text,
    walk,
)
from contract_check import CONTRACT_OWNERS

# workload -> (template unit, logical id prefix, service account, secrets it may read, may publish to the topic)
WORKLOADS: dict[str, tuple[str, str, frozenset[str], bool]] = {
    "calc": ("identity", "calc", frozenset({"AppSecretArn"}), True),
    "history": ("identity", "history", frozenset({"AppSecretArn", "CursorSecretArn"}), True),
    "migrate": ("identity", "migrate", frozenset({"MasterSecretArn", "AppSecretArn"}), False),
    "ingest": ("storage", "ingest", frozenset({"AppSecretArn"}), True),
}
LOGICAL = {"calc": "Calc", "history": "History", "migrate": "Migrate", "ingest": "Ingest"}
# Parameters whose value in the parameter files is a name published by a stack of this repository
OWN_ARNS = {"AppSecretArn", "MasterSecretArn", "CursorSecretArn", "AlertsTopicArn", "DataKeyArn"}
IAM_POLICY_TYPES = {"AWS::IAM::RolePolicy", "AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"}


def statements(unit: str, workload: str) -> list[dict[str, Any]]:
    resource = load_template(unit)["Resources"][f"{LOGICAL[workload]}RolePolicy"]
    return default_statements(resource["Properties"]["PolicyDocument"]["Statement"])


def as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def test_the_identity_unit_is_in_the_stack_list_before_storage() -> None:
    for env in ENVIRONMENTS:
        units = [entry["unit"] for entry in load_stacks()["environments"][env]]
        assert units.index("database") < units.index("identity") < units.index("storage")
        entry = next(e for e in load_stacks()["environments"][env] if e["unit"] == "identity")
        assert entry["stack"] == f"stk-useast2-oecalc-eks-identity-{env}"
        assert entry["template"] == "aws/templates/identity.yaml"
        assert entry["sam"] is False


@pytest.mark.parametrize("workload", WORKLOADS)
def test_one_role_one_association_per_workload(workload: str) -> None:
    unit, _, _, _ = WORKLOADS[workload]
    name = LOGICAL[workload]
    resources = load_template(unit)["Resources"]
    role = resources[f"{name}Role"]
    assert role["Type"] == "AWS::IAM::Role"
    assert role["Properties"]["RoleName"] == {
        "Fn::Sub": f"iamr-${{RegionCode}}-${{Context}}-eks-{workload}-${{EnvType}}"
    }
    statement = role["Properties"]["AssumeRolePolicyDocument"]["Statement"]
    assert len(statement) == 1
    assert statement[0]["Principal"] == {"Service": "pods.eks.amazonaws.com"}
    assert statement[0]["Action"] == ["sts:AssumeRole", "sts:TagSession"]
    assert statement[0]["Condition"] == {
        "StringEquals": {
            "aws:SourceAccount": {"Ref": "AWS::AccountId"},
            "aws:RequestTag/kubernetes-namespace": {"Ref": "Namespace"},
            "aws:RequestTag/kubernetes-service-account": {"Ref": f"{name}ServiceAccount"},
            "aws:RequestTag/eks-cluster-name": {"Ref": "ClusterName"},
        }
    }, "the trust is bound to the cluster, namespace and service account of the association (review M-1)"
    assert "ManagedPolicyArns" not in role["Properties"], "no managed policy: the role has only its own policy"
    association = resources[f"{name}Association"]
    assert association["Type"] == "AWS::EKS::PodIdentityAssociation"
    properties = association["Properties"]
    assert properties["RoleArn"] == {"Fn::GetAtt": [f"{name}Role", "Arn"]}
    assert properties["ClusterName"] == {"Ref": "ClusterName"}
    assert properties["Namespace"] == {"Ref": "Namespace"}, "the namespace is never a literal"
    assert properties["ServiceAccount"] == {"Ref": f"{name}ServiceAccount"}
    assert resources[f"{name}RolePolicy"]["Properties"]["RoleName"] == {"Ref": f"{name}Role"}


def test_the_roles_are_distinct_and_the_service_accounts_are_distinct() -> None:
    accounts = []
    for workload, (unit, *_rest) in WORKLOADS.items():
        spec = load_template(unit)["Parameters"][f"{LOGICAL[workload]}ServiceAccount"]
        assert spec["Type"] == "String"
        assert spec["Default"] == workload
        assert re.fullmatch(spec["AllowedPattern"], workload)
        accounts.append(spec["Default"])
    assert len(set(accounts)) == len(accounts)


@pytest.mark.parametrize("unit", ["identity", "storage"])
@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_namespace_comes_from_the_contract(unit: str, env: str) -> None:
    spec = load_template(unit)["Parameters"]["Namespace"]
    assert spec["Type"] == "AWS::SSM::Parameter::Value<String>"
    assert load_parameters(env)["Parameters"]["Namespace"] == f"/platform/{env}/apps/{APP_NAME}/namespace"
    assert f"apps/{APP_NAME}/namespace" in APP_CONTRACT_VALUES
    assert CONTRACT_OWNERS[f"apps/{APP_NAME}/namespace"] == "apps"  # the preflight requires it
    for node in walk(load_template(unit)["Resources"]):
        if isinstance(node, dict) and "Namespace" in node:
            assert node["Namespace"] == {"Ref": "Namespace"}
    assert not re.search(r"(?m)^\s*Namespace:\s*calculator\b", template_text(unit))


@pytest.mark.parametrize("workload", WORKLOADS)
def test_each_role_is_limited_to_the_resources_of_this_application(workload: str) -> None:
    unit, _, secrets, topic = WORKLOADS[workload]
    for statement in statements(unit, workload):
        assert statement["Effect"] == "Allow", "the policies only allow"
        for action in as_list(statement["Action"]):
            assert "*" not in action, f"{workload}: wildcard action {action}"
        template = load_template(unit)
        for resource in as_list(statement["Resource"]):
            if isinstance(resource, dict) and "Ref" in resource:
                # a stack parameter: its value must be a name published by this repository
                assert resource["Ref"] in OWN_ARNS | {"AppSecretArn"}, f"{workload}: {resource}"
                assert template["Parameters"][resource["Ref"]]["Type"] == "AWS::SSM::Parameter::Value<String>"
                for env in ENVIRONMENTS:
                    assert load_parameters(env)["Parameters"][resource["Ref"]].startswith(f"{OWN_PREFIX}{env}/")
            else:
                # resources of the same stack (the ingest bucket and queue): exact ARN or a prefix of that bucket
                text = str(resource)
                assert "Fn::GetAtt" in text or "IngestBucket.Arn" in text or "IngestQueue" in text, (
                    f"{workload}: unexpected resource {resource}"
                )
                assert "key/*" not in text
                assert "secret:*" not in text and ":*:" not in text
    allowed_secrets = {
        resource["Ref"]
        for statement in statements(unit, workload)
        if "secretsmanager:GetSecretValue" in as_list(statement["Action"])
        for resource in as_list(statement["Resource"])
    }
    assert allowed_secrets == secrets
    published = any(
        "sns:Publish" in as_list(statement["Action"]) and statement["Resource"] == {"Ref": "AlertsTopicArn"}
        for statement in statements(unit, workload)
    )
    assert published is topic


def test_only_the_migration_role_reads_the_master_secret_and_only_history_the_cursor_secret() -> None:
    for workload, (unit, _, secrets, _) in WORKLOADS.items():
        assert ("MasterSecretArn" in secrets) is (workload == "migrate")
        assert ("CursorSecretArn" in secrets) is (workload == "history")
        text = str(statements(unit, workload))
        assert ("MasterSecretArn" in text) is (workload == "migrate")
        assert ("CursorSecretArn" in text) is (workload == "history")


@pytest.mark.parametrize("workload", WORKLOADS)
def test_no_wildcard_on_secrets_buckets_or_keys(workload: str) -> None:
    unit, *_ = WORKLOADS[workload]
    for statement in statements(unit, workload):
        for resource in as_list(statement["Resource"]):
            assert resource != "*"
            text = str(resource)
            kind = ("secretsmanager" in str(statement["Action"]), "s3:" in str(statement["Action"]))
            if any(kind):
                assert text.count("*") == (1 if "/" in text and kind[1] else 0), f"{workload}: {resource}"
            if "kms:" in str(statement["Action"]):
                assert resource == {"Ref": "DataKeyArn"}, f"{workload}: a key grant must name the key"
                condition = statement["Condition"]
                assert condition["ForAnyValue:StringEquals"]["kms:ResourceAliases"] == [{"Ref": "DataKeyAlias"}]
                assert "kms:ViaService" in condition["StringEquals"]
    # buckets: only prefixes of the ingestion bucket of this stack, never a bucket pattern
    if workload == "ingest":
        for statement in statements(unit, workload):
            for resource in as_list(statement["Resource"]):
                if "s3:" in str(statement["Action"]):
                    assert "IngestBucket" in str(resource)


def test_no_statement_of_the_identity_unit_names_a_wildcard_arn() -> None:
    text = template_text("identity")
    assert 'Resource: "*"' not in text
    assert "key/*" not in text
    assert "secret:*" not in text
    assert "ImportValue" not in text


def test_the_identity_unit_has_no_role_without_a_workload_and_no_user_or_group() -> None:
    resources = load_template("identity")["Resources"]
    roles = {n for n, r in resources.items() if r["Type"] == "AWS::IAM::Role"}
    assert roles == {"CalcRole", "HistoryRole", "MigrateRole"}
    assert {r["Type"] for r in resources.values()} <= {
        "AWS::IAM::Role",
        "AWS::IAM::RolePolicy",
        "AWS::EKS::PodIdentityAssociation",
    }


@pytest.mark.parametrize(
    "unit", ["security", "network", "registry", "database", "rotation", "identity", "storage", "proxytarget", "alarms"]
)
def test_the_node_role_carries_no_application_permission(unit: str) -> None:
    """The node role belongs to the platform; this repository only names it as the principal that pulls images."""
    template = load_template(unit)
    for name, resource in template.get("Resources", {}).items():
        if resource["Type"] in IAM_POLICY_TYPES | {"AWS::IAM::Role"}:
            properties = resource["Properties"]
            attached = [properties.get("RoleName")] + as_list(properties.get("Roles", []))
            assert "PlatformNodeRoleName" not in str(attached), f"{unit}.{name} attaches to the node role"
            assert "-node-" not in str(properties.get("RoleName", "")), f"{unit}.{name} is a node role"
    if unit != "registry":
        assert "PlatformNodeRoleName" not in template.get("Parameters", {})


def test_the_node_role_may_only_pull_images_of_the_registry() -> None:
    policy = load_template("registry")["Resources"]["Repository"]["Properties"]["RepositoryPolicyText"]
    (statement,) = policy["Statement"]
    assert set(statement["Action"]) == {
        "ecr:BatchCheckLayerAvailability",
        "ecr:BatchGetImage",
        "ecr:GetDownloadUrlForLayer",
    }


def test_the_cursor_secret_arn_is_published_to_the_identity_unit() -> None:
    names = {
        r["Properties"]["Name"]["Fn::Sub"]
        for r in load_template("database")["Resources"].values()
        if r["Type"] == "AWS::SSM::Parameter"
    }
    assert "/${Context}-eks/${EnvType}/database/cursor-secret-arn" in names
    for env in ENVIRONMENTS:
        assert load_parameters(env)["Parameters"]["CursorSecretArn"] == f"{OWN_PREFIX}{env}/database/cursor-secret-arn"


def test_the_rotation_function_uses_the_database_port_parameter() -> None:
    """Review condition L-2: the port is one parameter, not a literal."""
    rotation = load_template("rotation")
    assert "5432" not in str(rotation["Resources"]).replace("Default", "")
    assert (
        rotation["Parameters"]["DatabasePort"]["Default"]
        == load_template("network")["Parameters"]["DatabasePort"]["Default"]
    )
    variables = rotation["Resources"]["RotationFunction"]["Properties"]["Environment"]["Variables"]
    assert variables["DB_PORT"] == {"Fn::Sub": "${DatabasePort}"}


def test_the_endpoint_description_names_the_instance() -> None:
    """Review condition L-5."""
    description = load_template("rotation")["Parameters"]["EndpointAddress"]["Description"]
    assert "instance endpoint" in description.lower()
    assert "not the proxy" in description.lower()
