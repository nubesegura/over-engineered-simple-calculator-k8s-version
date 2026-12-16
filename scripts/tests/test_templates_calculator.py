"""Calculator templates (task M4.1): contract 1.1.0 through SSM, no exports or imports, no rule on a platform group,
names, tags, key use by alias."""

from __future__ import annotations

import re
from typing import Any

import pytest
from calc_cfn import (
    APP_CONTRACT_VALUES,
    ENVIRONMENTS,
    MANDATORY_TAGS,
    OWN_PREFIX,
    TEMPLATES,
    UNITS,
    load_parameters,
    load_stacks,
    load_template,
    ssm_parameters,
    template_text,
    walk,
)
from contract_check import (
    CONTRACT_OWNERS,
    PLATFORM_REPOSITORY,
    contract_messages,
    missing_parameter_message,
)

ACCOUNT_NUMBER = re.compile(r"(?<![0-9A-Za-z_-])\d{12}(?![0-9A-Za-z_-])")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def test_every_unit_has_its_template() -> None:
    present = {path.stem for path in TEMPLATES.glob("*.yaml")}
    assert present == set(UNITS)


@pytest.mark.parametrize("unit", UNITS)
def test_no_import_of_a_cloudformation_export(unit: str) -> None:
    template = load_template(unit)
    assert "ImportValue" not in template_text(unit)
    assert not [node for node in walk(template) if isinstance(node, dict) and "Fn::ImportValue" in node]


@pytest.mark.parametrize("unit", UNITS)
def test_no_output_is_exported(unit: str) -> None:
    for name, output in load_template(unit).get("Outputs", {}).items():
        assert "Export" not in output, f"{unit}: output {name} is exported"


def test_the_import_check_fails_when_an_import_is_planted() -> None:
    planted: dict[str, Any] = {"Resources": {"X": {"Properties": {"A": {"Fn::ImportValue": "other:Value"}}}}}
    assert [node for node in walk(planted) if isinstance(node, dict) and "Fn::ImportValue" in node]


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_ssm_parameter_values_are_names_of_this_environment(env: str) -> None:
    values = load_parameters(env)["Parameters"]
    used = {name for unit in UNITS for name in ssm_parameters(unit)}
    for name in used:
        assert name in values, f"{env}: no value for the SSM parameter {name}"
        value = values[name]
        assert value.startswith((f"/platform/{env}/", f"{OWN_PREFIX}{env}/")), (
            f"{env}: {name} points outside the contract"
        )
    platform = {v.removeprefix(f"/platform/{env}/") for v in values.values() if v.startswith("/platform/")}
    allowed = set(CONTRACT_OWNERS) | set(APP_CONTRACT_VALUES)
    assert platform <= allowed, f"{env}: parameters outside the stable contract: {platform - allowed}"


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_no_parameter_of_the_other_environment(env: str) -> None:
    other = "prod" if env == "dev" else "dev"
    text = (TEMPLATES.parent / "parameters" / f"{env}.json").read_text(encoding="utf-8")
    assert f"/{other}/" not in text
    assert f'-{other}"' not in text


def test_own_ssm_values_are_published_by_the_stack_that_owns_them() -> None:
    published: dict[str, str] = {}
    for unit in UNITS:
        for resource in load_template(unit).get("Resources", {}).values():
            if resource["Type"] == "AWS::SSM::Parameter":
                name = resource["Properties"]["Name"]["Fn::Sub"]
                assert name.startswith("/${Context}-eks/${EnvType}/" + unit + "/"), f"{unit}: {name}"
                published[name.rsplit("/", 1)[1]] = unit
    values = load_parameters("dev")["Parameters"]
    for unit in UNITS:
        for name in ssm_parameters(unit):
            value = values[name]
            if value.startswith(OWN_PREFIX):
                parts = value.split("/")
                assert parts[3] != unit, f"{unit} reads its own value {name}"
                assert published.get(parts[-1]) == parts[3], f"{value} is not published by the {parts[3]} stack"


@pytest.mark.parametrize("unit", UNITS)
def test_context_and_names(unit: str) -> None:
    template = load_template(unit)
    assert template["Parameters"]["Context"]["Default"] == "oecalc"
    for node in walk(template.get("Resources", {})):
        if isinstance(node, dict) and "Fn::Sub" in node and isinstance(node["Fn::Sub"], str):
            sub = node["Fn::Sub"]
            if re.match(r"^(alias/)?[a-z]+-\$\{RegionCode\}-", sub):
                assert "${Context}" in sub, f"{unit}: name without the context: {sub}"


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_parameter_file_context_tags_and_account_data(env: str) -> None:
    data = load_parameters(env)
    assert data["Parameters"]["Context"] == "oecalc"
    assert data["Parameters"]["EnvType"] == env
    assert set(MANDATORY_TAGS) <= set(data["Tags"])
    assert data["Tags"]["env-type"] == env
    text = (TEMPLATES.parent / "parameters" / f"{env}.json").read_text(encoding="utf-8")
    assert not ACCOUNT_NUMBER.search(text)
    assert not EMAIL.search(text)


@pytest.mark.parametrize("unit", UNITS)
def test_no_account_number_or_email_in_the_templates(unit: str) -> None:
    text = template_text(unit)
    assert not ACCOUNT_NUMBER.search(text)
    assert not EMAIL.search(text)


def test_elb_log_delivery_account_is_not_stored_in_a_file() -> None:
    for env in ENVIRONMENTS:
        assert "ElbLogDeliveryAccountId" not in load_parameters(env)["Parameters"]
    assert "ElbLogDeliveryAccountId" in load_template("storage")["Parameters"]


@pytest.mark.parametrize("unit", UNITS)
def test_kms_actions_in_iam_policies_name_a_key_alias(unit: str) -> None:
    for name, resource in load_template(unit).get("Resources", {}).items():
        if resource["Type"] == "AWS::KMS::Key":
            continue
        for node in walk(resource):
            if not (isinstance(node, dict) and "Action" in node and "Effect" in node):
                continue
            actions = node["Action"] if isinstance(node["Action"], list) else [node["Action"]]
            if node["Effect"] == "Allow" and any(str(a).startswith("kms:") for a in actions):
                condition = node.get("Condition", {})
                aliases = condition.get("ForAnyValue:StringEquals", {}).get("kms:ResourceAliases")
                assert aliases, f"{unit}.{name}: a kms grant without a key alias condition"
                resource_arn = node.get("Resource")
                in_account = isinstance(resource_arn, dict) and str(resource_arn.get("Fn::Sub", "")).startswith(
                    "arn:${AWS::Partition}:kms:${AWS::Region}:${AWS::AccountId}:key/"
                )
                exact = resource_arn == {"Ref": "DataKeyArn"}
                assert resource_arn == "*" or in_account or exact, f"{unit}.{name}: a kms grant outside this account"
                assert "kms:ViaService" in condition.get("StringEquals", {}), f"{unit}.{name}: no ViaService"
                assert "kms:*" not in actions, f"{unit}.{name}: kms:*"


def test_the_platform_keys_are_not_used() -> None:
    for unit in UNITS:
        text = template_text(unit)
        assert "platform-key-aliases" not in text
        assert "-platform-secrets-" not in text


def test_the_stack_list_has_only_application_units() -> None:
    stacks = load_stacks()
    assert stacks["repository"] == "over-engineered-simple-calculator-k8s-version"
    for env in ENVIRONMENTS:
        entries = stacks["environments"][env]
        assert [entry["unit"] for entry in entries] == list(UNITS)
        for entry in entries:
            assert entry["stack"] == f"stk-useast2-oecalc-eks-{entry['unit']}-{env}"
            assert entry["template"] == f"aws/templates/{entry['unit']}.yaml"


def test_the_environments_expose_the_same_parameter_names() -> None:
    assert set(load_parameters("dev")["Parameters"]) == set(load_parameters("prod")["Parameters"])


def test_every_contract_parameter_read_has_a_platform_owner() -> None:
    for env in ENVIRONMENTS:
        values = load_parameters(env)["Parameters"]
        for value in values.values():
            if value.startswith("/platform/"):
                assert value.removeprefix(f"/platform/{env}/") in {*CONTRACT_OWNERS, *APP_CONTRACT_VALUES}


def test_missing_parameter_message_names_the_parameter_and_the_platform_stack() -> None:
    present = {f"/platform/dev/{name}" for name in CONTRACT_OWNERS} - {"/platform/dev/network/private-subnet-ids"}
    messages = contract_messages("dev", lambda name: name in present)
    assert messages == [missing_parameter_message("dev", "network/private-subnet-ids")]
    assert "/platform/dev/network/private-subnet-ids" in messages[0]
    assert "stk-useast2-platform-network-dev" in messages[0]
    assert PLATFORM_REPOSITORY in messages[0]


def test_all_present_gives_no_message_and_prod_names_its_own_stack() -> None:
    assert contract_messages("prod", lambda _name: True) == []
    message = contract_messages("prod", lambda name: not name.endswith("cluster/name"))
    assert len(message) == 1
    assert "/platform/prod/cluster/name" in message[0]
    assert "stk-useast2-platform-cluster-prod" in message[0]


def test_the_message_never_prints_a_value() -> None:
    message = missing_parameter_message("dev", "network/vpc-id")
    assert "vpc-0" not in message
    assert message.endswith("No value was read or printed.")


# Resource types that attach a rule to the group named in GroupId
RULE_TYPES = {"AWS::EC2::SecurityGroupIngress", "AWS::EC2::SecurityGroupEgress"}
# Contract parameters that name a security group of the platform: no stack of this repository may write on them
PLATFORM_GROUP_PARAMETERS = {"NodeSecurityGroupId"}


@pytest.mark.parametrize("unit", UNITS)
def test_no_rule_is_written_on_a_security_group_of_the_platform(unit: str) -> None:
    """Contract 1.1.0: the platform writes every rule on its node and load balancer groups; no stack here does."""
    template = load_template(unit)
    for name, resource in template.get("Resources", {}).items():
        if resource["Type"] in RULE_TYPES:
            group = resource["Properties"]["GroupId"]
            assert "Ref" in group, f"{unit}: {name} names its group in a way this test cannot follow"
            assert group["Ref"] not in PLATFORM_GROUP_PARAMETERS, f"{unit}: {name} writes on a platform group"
            assert template["Resources"][group["Ref"]]["Type"] == "AWS::EC2::SecurityGroup", f"{unit}: {name}"
    text = template_text(unit)
    for action in ("AuthorizeSecurityGroupEgress", "RevokeSecurityGroupEgress", "AuthorizeSecurityGroupIngress"):
        assert action not in text


def test_the_node_group_is_only_a_source_of_ingress_rules_of_this_stack() -> None:
    resources = load_template("network")["Resources"]
    for name, resource in resources.items():
        properties = resource["Properties"]
        uses = [n for n in walk(properties) if n == {"Ref": "NodeSecurityGroupId"}]
        if uses:
            assert resource["Type"] == "AWS::EC2::SecurityGroupIngress", name
            assert properties["SourceSecurityGroupId"] == {"Ref": "NodeSecurityGroupId"}, name
    assert not [
        n
        for n, r in resources.items()
        if r["Type"] == "AWS::EC2::SecurityGroupEgress" and "NodeSecurityGroupId" in str(r["Properties"])
    ]


def test_the_load_balancer_groups_are_the_platforms_and_none_is_created_here() -> None:
    names = {
        str(resource["Properties"].get("GroupName"))
        for unit in UNITS
        for resource in load_template(unit).get("Resources", {}).values()
        if resource["Type"] == "AWS::EC2::SecurityGroup"
    }
    assert names and not [n for n in names if "-alb-" in n or "albfrontend" in n or "albbackend" in n]
    assert "AlbSecurityGroupId" not in load_template("network").get("Outputs", {})


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_the_node_role_name_is_read_from_the_contract(env: str) -> None:
    parameter = load_template("registry")["Parameters"]["PlatformNodeRoleName"]
    assert parameter["Type"] == "AWS::SSM::Parameter::Value<String>"
    assert load_parameters(env)["Parameters"]["PlatformNodeRoleName"] == f"/platform/{env}/cluster/node-role-name"
    assert CONTRACT_OWNERS["cluster/node-role-name"] == "cluster"
    policy = load_template("registry")["Resources"]["Repository"]["Properties"]["RepositoryPolicyText"]
    (statement,) = policy["Statement"]
    assert statement["Action"] == ["ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
    assert "${PlatformNodeRoleName}" in str(statement["Condition"]["ArnEquals"]["aws:PrincipalArn"])
    assert statement["Principal"]["AWS"]["Fn::Sub"].endswith(":root"), "the condition narrows the account principal"
