"""Tests of scripts/gitops_values.py with fake boto3 clients (spec 003, task M4.5, condition 3): no AWS."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import gitops_values as gv
import pytest
import yaml
from conftest import REPO

ENV = {"COGNITO_USER_POOL_ID": "us-east-2_AbCdEfGhI", "COGNITO_APP_CLIENT_ID": "a1b2c3d4e5f6g7h8i9j0k1l2"}
FRONTEND = "sg-0123456789abcdef0"
# Real shape of the secret that RDS manages (same value as the tests of the platform repository)
MASTER_ARN = "arn:aws:secretsmanager:us-east-2:123456789012:secret:rds!db-1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d-AbC123"
CHART = {"namespace": {"name": "calculator"}, "ingress": {"className": "alb-calculator"}}

OUTPUTS = {
    "registry": {"RepositoryUri": "123456789012.dkr.ecr.us-east-2.amazonaws.com/ecr-useast2-oecalc-eks-dev"},
    "security": {"AlertsTopicArn": "arn:aws:sns:us-east-2:123456789012:sns-useast2-oecalc-eks-alerts-dev"},
    "database": {
        "AppSecretArn": "arn:aws:secretsmanager:us-east-2:123456789012:secret:oecalc-app-AbCdEf",
        "MasterSecretArn": MASTER_ARN,
        "CursorSecretArn": "arn:aws:secretsmanager:us-east-2:123456789012:secret:oecalc-cursor-AbCdEf",
        "ProxyEndpoint": "proxy.proxy-abc.us-east-2.rds.amazonaws.com",
        "EndpointAddress": "db.abc.us-east-2.rds.amazonaws.com",
        "DbName": "calculator",
    },
    "storage": {
        "IngestQueueUrl": "https://sqs.us-east-2.amazonaws.com/123456789012/sqs-useast2-oecalc-eks-ingest-dev",
        "IngestBucketName": "bckt-useast2-oecalc-eks-ingest-123456789012-dev",
    },
}
PARAMETERS = {
    "/platform/dev/apps/calculator/namespace": "calculator",
    "/platform/dev/apps/calculator/ingress-class": "alb-calculator",
    "/platform/dev/apps/calculator/alb-frontend-security-group-id": FRONTEND,
    "/oecalc/dev/api-certificate-arn": (
        "arn:aws:acm:us-east-2:123456789012:certificate/00000000-0000-0000-0000-000000000000"
    ),
}
CONFIG = {"Parameters": {"EnvType": "dev", "Context": "oecalc", "WebOrigin": "https://app.example.invalid"}}


class FakeSource:
    def __init__(self, outputs: Mapping[str, Mapping[str, str]], parameters: Mapping[str, str]) -> None:
        self.outputs = {unit: dict(values) for unit, values in outputs.items()}
        self.parameters = dict(parameters)

    def output(self, unit: str, key: str) -> str | None:
        return self.outputs.get(unit, {}).get(key)

    def parameter(self, name: str) -> str | None:
        return self.parameters.get(name)


def source() -> FakeSource:
    return FakeSource(OUTPUTS, PARAMETERS)


def collect(src: FakeSource | None = None, **kwargs: Any) -> dict[str, str]:
    options: dict[str, Any] = {"env": "dev", "config": CONFIG, "environ": ENV, "chart": CHART}
    options.update(kwargs)
    return gv.collect_values(src or source(), **options)


def test_the_published_keys_are_the_registration_allowlist() -> None:
    values = collect()
    assert set(values) == set(gv.PUBLISHED_KEYS) - gv.OPTIONAL_KEYS - set(gv.DYNAMODB_KEYS)
    # the keys that aws/registrations/<env>.json of the platform allows for the calculator (gitopsValues)
    allowed = {
        "image.repository", "app.alertsTopicArn", "app.appSecretArn", "app.masterSecretArn", "cursor.secretArn",
        "app.dbHost", "app.dbInstanceHost", "app.dbName", "app.allowedOrigin", "ingress.certificateArn",
        "ingress.securityGroupId", "ingress.wafAclArn", "auth.userPoolId",
        "auth.appClientId", "ingest.queueUrl", "ingest.bucketName", "app.dataStore", "app.historyTableName",
    }  # fmt: skip
    assert set(gv.PUBLISHED_KEYS) - allowed == set()  # H-2: the backend group is passed by the platform, not published
    assert {"ingress.wafAclArn"} == gv.OPTIONAL_KEYS  # only when the parameter file names the ACL (prod)


def test_the_frontend_group_is_the_platform_group_of_the_application_and_the_backend_one_is_not_published() -> None:
    values = collect()
    assert values["ingress.securityGroupId"] == FRONTEND
    assert "ingress.backendSecurityGroupId" not in values


def test_values_come_from_the_stacks_the_parameter_file_and_the_environment() -> None:
    values = collect()
    assert values["image.repository"] == OUTPUTS["registry"]["RepositoryUri"]
    assert values["app.dbHost"] == OUTPUTS["database"]["ProxyEndpoint"]
    assert values["app.dbInstanceHost"] == OUTPUTS["database"]["EndpointAddress"]
    assert values["ingest.bucketName"] == OUTPUTS["storage"]["IngestBucketName"]
    assert "ingress.accessLogs.bucket" not in values  # the platform class owns the access logs
    assert values["app.allowedOrigin"] == "https://app.example.invalid"
    assert values["auth.userPoolId"] == ENV["COGNITO_USER_POOL_ID"]


@pytest.mark.parametrize(
    "bad",
    [
        MASTER_ARN.replace("rds!db-", "rds!cluster-"),  # another service prefix
        MASTER_ARN.replace("rds!db-", "events!connection/"),  # another service
        MASTER_ARN.replace("us-east-2", "us-west-2"),  # another Region
        MASTER_ARN.replace("-1e2f3a4b5c6d", ""),  # not a uuid
        MASTER_ARN.removesuffix("-AbC123"),  # no suffix
        "arn:aws:secretsmanager:us-east-2:123456789012:secret:oecalc-master-AbCdEf",  # the name we had invented
    ],
)
def test_the_master_secret_must_be_the_one_that_rds_manages(bad: str) -> None:
    outputs = {u: dict(o) for u, o in OUTPUTS.items()}
    assert collect()["app.masterSecretArn"] == MASTER_ARN
    outputs["database"]["MasterSecretArn"] = bad
    with pytest.raises(gv.ValuesError, match="app.masterSecretArn"):
        collect(FakeSource(outputs, PARAMETERS))


def test_the_web_acl_is_read_only_when_the_parameter_file_names_it() -> None:
    assert "ingress.wafAclArn" not in collect()
    acl = "arn:aws:wafv2:us-east-2:123456789012:regional/webacl/oecalc-acl/00000000-0000-0000-0000-000000000000"
    config = {"Parameters": {**CONFIG["Parameters"], "WafAclParameterName": "/oecalc/prod/waf-web-acl-arn"}}
    src = FakeSource(OUTPUTS, {**PARAMETERS, "/oecalc/prod/waf-web-acl-arn": acl})
    assert collect(src, config=config)["ingress.wafAclArn"] == acl
    with pytest.raises(gv.ValuesError, match="ingress.wafAclArn"):
        collect(source(), config=config)


@pytest.mark.parametrize(
    ("unit", "key", "message"),
    [
        ("registry", "RepositoryUri", "image.repository"),
        ("database", "ProxyEndpoint", "app.dbHost"),
        ("storage", "IngestQueueUrl", "ingest.queueUrl"),
    ],
)
def test_a_missing_stack_output_names_the_key_and_the_output(unit: str, key: str, message: str) -> None:
    outputs = {u: {k: v for k, v in o.items() if not (u == unit and k == key)} for u, o in OUTPUTS.items()}
    with pytest.raises(gv.ValuesError, match=message) as failure:
        collect(FakeSource(outputs, PARAMETERS))
    assert key in str(failure.value) and unit in str(failure.value)


@pytest.mark.parametrize("name", [n for n in PARAMETERS if "namespace" not in n and "ingress-class" not in n])
def test_a_missing_platform_or_shared_parameter_names_the_parameter(name: str) -> None:
    parameters = {k: v for k, v in PARAMETERS.items() if k != name}
    with pytest.raises(gv.ValuesError, match=name):
        collect(FakeSource(OUTPUTS, parameters))


@pytest.mark.parametrize("variable", ["COGNITO_USER_POOL_ID", "COGNITO_APP_CLIENT_ID"])
def test_a_missing_identity_variable_is_named(variable: str) -> None:
    with pytest.raises(gv.ValuesError, match=variable):
        collect(environ={k: v for k, v in ENV.items() if k != variable})


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("ingress.securityGroupId", "not-a-group"),
        ("app.dbHost", "host.example.com, other"),
        ("app.dbName", "x" * 70),
        ("ingest.queueUrl", "http://insecure.example"),
    ],
)
def test_a_value_with_an_unexpected_format_is_refused_without_printing_it(key: str, bad: str) -> None:
    lookup = {
        "ingress.securityGroupId": ("p", "/platform/dev/apps/calculator/alb-frontend-security-group-id"),
        "app.dbHost": ("o", ("database", "ProxyEndpoint")),
        "app.dbName": ("o", ("database", "DbName")),
        "ingest.queueUrl": ("o", ("storage", "IngestQueueUrl")),
    }[key]
    outputs = {u: dict(o) for u, o in OUTPUTS.items()}
    parameters = dict(PARAMETERS)
    if lookup[0] == "p":
        parameters[str(lookup[1])] = bad
    else:
        unit, name = lookup[1]
        outputs[unit][name] = bad
    with pytest.raises(gv.ValuesError, match="unexpected format") as failure:
        collect(FakeSource(outputs, parameters))
    assert bad not in str(failure.value) and key in str(failure.value)


@pytest.mark.parametrize("bad", ["a,b", "a{b", "a]b", "a=b", "a\\b", 'a"b', "a'b", "a\nb"])
def test_the_characters_that_the_platform_refuses_never_reach_the_parameter_store(bad: str) -> None:
    with pytest.raises(gv.ValuesError, match="unexpected format"):
        collect(environ={**ENV, "COGNITO_APP_CLIENT_ID": bad})


def test_the_chart_must_agree_with_the_contract_on_namespace_and_ingress_class() -> None:
    with pytest.raises(gv.ValuesError, match="namespace"):
        collect(chart={"namespace": {"name": "other"}, "ingress": {"className": "alb-calculator"}})
    with pytest.raises(gv.ValuesError, match="ingress class"):
        collect(chart={"namespace": {"name": "calculator"}, "ingress": {"className": "alb-other"}})
    with pytest.raises(gv.ValuesError, match="namespace"):
        collect(FakeSource(OUTPUTS, {**PARAMETERS, "/platform/dev/apps/calculator/namespace": "renamed"}))


def test_the_real_chart_agrees_with_the_contract_names() -> None:
    chart = yaml.safe_load((REPO / "chart" / "values.yaml").read_text(encoding="utf-8"))
    assert collect(chart=chart)  # namespace and ingress class of the real chart are the ones the contract publishes


# --------------------------------------------------------------------------- publish and delete
class FakeSsm:
    class exceptions:  # noqa: N801
        class ParameterNotFound(Exception):  # noqa: N818
            pass

    def __init__(self, existing: set[str] | None = None) -> None:
        self.params: dict[str, dict[str, Any]] = {}
        self.tags: dict[str, list[dict[str, str]]] = {}
        self.existing = set(existing or set())

    def put_parameter(self, **kw: Any) -> None:
        assert kw["Overwrite"] is True and kw["Type"] == "String"
        assert "Tier" not in kw or kw["Tier"] == "Standard"
        self.params[kw["Name"]] = kw

    def add_tags_to_resource(self, **kw: Any) -> None:
        self.tags[kw["ResourceId"]] = kw["Tags"]

    def delete_parameter(self, Name: str) -> None:  # noqa: N803
        if Name not in self.existing:
            raise self.exceptions.ParameterNotFound
        self.existing.discard(Name)


TAGS = {
    "team-owner": "t",
    "project-name": "p",
    "app-name": "a",
    "repo-name": "calculator-repo",
    "env-type": "dev",
}


def test_publish_writes_every_value_under_the_context_path_with_the_five_tags() -> None:
    ssm = FakeSsm()
    values = collect()
    names = gv.publish_values(ssm, "dev", "oecalc", values, TAGS)
    assert sorted(names) == sorted(f"/oecalc/dev/gitops-values/{key}" for key in values)
    assert {n: p["Value"] for n, p in ssm.params.items()} == {
        f"/oecalc/dev/gitops-values/{k}": v for k, v in values.items()
    }
    for name in names:
        assert {t["Key"]: t["Value"] for t in ssm.tags[name]} == TAGS


def test_publish_refuses_missing_tags_and_a_bad_context_before_writing() -> None:
    ssm = FakeSsm()
    with pytest.raises(gv.ValuesError, match="missing tag values: app-name"):
        gv.publish_values(ssm, "dev", "oecalc", collect(), {**TAGS, "app-name": ""})
    with pytest.raises(gv.ValuesError, match="context"):
        gv.publish_values(ssm, "dev", "Bad/Context", collect(), TAGS)
    with pytest.raises(gv.ValuesError, match="dev or prod"):
        gv.publish_values(ssm, "stage", "oecalc", collect(), TAGS)
    assert ssm.params == {}


def test_delete_removes_what_exists_and_ignores_what_is_absent() -> None:
    existing = {f"/oecalc/dev/gitops-values/{key}" for key in gv.PUBLISHED_KEYS[:3]}
    ssm = FakeSsm(existing)
    assert gv.delete_values(ssm, "dev", "oecalc") == 3
    assert ssm.existing == set()
    assert gv.delete_values(ssm, "dev", "oecalc") == 0  # repeatable


def test_delete_also_removes_the_optional_web_acl_value() -> None:
    ssm = FakeSsm({"/oecalc/prod/gitops-values/ingress.wafAclArn"})
    assert gv.delete_values(ssm, "prod", "oecalc") == 1


# --------------------------------------------------------------------------- command line
def test_main_publish_prints_names_and_never_values(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    ssm = FakeSsm()
    clients = gv.Clients(ssm=ssm, source=source())
    environ = {
        **ENV,
        "TAG_TEAM_OWNER": "t",
        "TAG_PROJECT_NAME": "p",
        "TAG_APP_NAME": "a",
        "TAG_REPO_NAME": "calculator-repo",
    }
    assert gv.main(["publish", "--env", "dev"], clients=clients, environ=environ) == 0
    out = capsys.readouterr().out
    assert "/oecalc/dev/gitops-values/image.repository" in out
    assert OUTPUTS["registry"]["RepositoryUri"] not in out and FRONTEND not in out
    assert len(ssm.params) == len(gv.PUBLISHED_KEYS) - 1 - len(gv.DYNAMODB_KEYS)  # no web ACL in dev


def test_main_reports_a_refusal_with_exit_one_and_an_sdk_failure_with_the_code_only(
    capsys: pytest.CaptureFixture[str],
) -> None:
    ssm = FakeSsm()
    broken = FakeSource({}, PARAMETERS)
    assert gv.main(["publish", "--env", "dev"], clients=gv.Clients(ssm, broken), environ=ENV) == gv.EXIT_REFUSED
    assert "image.repository" in capsys.readouterr().err
    assert ssm.params == {}

    class Denied(FakeSource):
        def parameter(self, name: str) -> str | None:
            error = Exception("arn:aws:ssm:us-east-2:123456789012:parameter/x")
            error.response = {"Error": {"Code": "AccessDeniedException"}}  # type: ignore[attr-defined]
            raise error

    code = gv.main(["publish", "--env", "dev"], clients=gv.Clients(ssm, Denied(OUTPUTS, {})), environ=ENV)
    err = capsys.readouterr().err
    assert code == gv.EXIT_ACCESS and "AccessDeniedException" in err and "123456789012" not in err


def test_main_delete(capsys: pytest.CaptureFixture[str]) -> None:
    ssm = FakeSsm({"/oecalc/dev/gitops-values/image.repository"})
    assert gv.main(["delete", "--env", "dev"], clients=gv.Clients(ssm, source()), environ={}) == 0
    assert "1 of" in capsys.readouterr().out


def test_the_stack_source_reads_outputs_and_parameters_through_the_clients() -> None:
    class Cfn:
        def describe_stacks(self, StackName: str) -> dict[str, Any]:  # noqa: N803
            assert StackName == "stk-useast2-oecalc-eks-registry-dev"
            return {"Stacks": [{"Outputs": [{"OutputKey": "RepositoryUri", "OutputValue": "uri"}]}]}

    class Ssm:
        def get_parameter(self, Name: str) -> dict[str, Any]:  # noqa: N803
            return {"Parameter": {"Value": "v:" + Name}}

    stack_source = gv.AwsSource(Cfn(), Ssm(), {"registry": "stk-useast2-oecalc-eks-registry-dev"})
    assert stack_source.output("registry", "RepositoryUri") == "uri"
    assert stack_source.output("registry", "Other") is None
    assert stack_source.parameter("/x") == "v:/x"


# --------------------------------------------------------------------------- review fixes
def test_publish_removes_the_optional_value_that_is_no_longer_configured() -> None:
    stale = "/oecalc/dev/gitops-values/ingress.wafAclArn"
    ssm = FakeSsm({stale})
    gv.publish_values(ssm, "dev", "oecalc", collect(), TAGS)
    assert stale not in ssm.existing  # the registration must not keep applying an old ACL


def test_publish_keeps_the_optional_value_that_is_configured() -> None:
    acl = "arn:aws:wafv2:us-east-2:123456789012:regional/webacl/oecalc-acl/00000000-0000-0000-0000-000000000000"
    config = {"Parameters": {**CONFIG["Parameters"], "WafAclParameterName": "/oecalc/prod/waf-web-acl-arn"}}
    src = FakeSource(OUTPUTS, {**PARAMETERS, "/oecalc/prod/waf-web-acl-arn": acl})
    name = "/oecalc/dev/gitops-values/ingress.wafAclArn"
    ssm = FakeSsm({name})
    gv.publish_values(ssm, "dev", "oecalc", collect(src, config=config), TAGS)
    assert name in ssm.existing and ssm.params[name]["Value"] == acl


def test_the_region_patterns_follow_the_region_setting() -> None:
    environ = {
        "AWS_REGION": "eu-west-1",
        "COGNITO_USER_POOL_ID": "eu-west-1_AbCdEfGhI",
        "COGNITO_APP_CLIENT_ID": ENV["COGNITO_APP_CLIENT_ID"],
    }

    def regional(text: str) -> str:
        return text.replace("us-east-2", "eu-west-1").replace("useast2", "euwest1")

    outputs = {u: {k: regional(v) for k, v in o.items()} for u, o in OUTPUTS.items()}
    parameters = {k: regional(v) if k.endswith("api-certificate-arn") else v for k, v in PARAMETERS.items()}
    values = collect(FakeSource(outputs, parameters), environ=environ)
    assert values["auth.userPoolId"] == "eu-west-1_AbCdEfGhI"
    with pytest.raises(gv.ValuesError, match="image.repository"):  # a us-east-2 value in another region is refused
        collect(FakeSource(OUTPUTS, PARAMETERS), environ=environ)


def test_a_region_with_an_unexpected_format_is_refused() -> None:
    with pytest.raises(gv.ValuesError, match="region"):
        collect(environ={**ENV, "AWS_REGION": "us-east-2|.*"})


def test_a_missing_parameter_is_none_and_any_other_error_is_raised() -> None:
    class Ssm:
        def __init__(self, code: str) -> None:
            self.code = code

        def get_parameter(self, Name: str) -> dict[str, Any]:  # noqa: N803
            error = Exception("x")
            error.response = {"Error": {"Code": self.code}}  # type: ignore[attr-defined]
            raise error

    assert gv.AwsSource(None, Ssm("ParameterNotFound"), {}).parameter("/x") is None
    with pytest.raises(Exception, match="x"):
        gv.AwsSource(None, Ssm("AccessDeniedException"), {}).parameter("/x")


def test_the_terraform_outputs_give_the_same_chart_values(tmp_path: Path) -> None:
    for key, (unit, output) in gv.OUTPUT_KEYS.items():
        tf_unit, tf_output = gv.TERRAFORM_OUTPUT_KEYS[key]
        path = tmp_path / f"{tf_unit}.json"
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        data[tf_output] = {"value": OUTPUTS[unit][output]}
        path.write_text(json.dumps(data), encoding="utf-8")
    assert set(gv.TERRAFORM_OUTPUT_KEYS) == set(gv.OUTPUT_KEYS)
    outputs = gv.OutputsSource(tmp_path, source())
    options: dict[str, Any] = {"env": "dev", "config": CONFIG, "environ": ENV, "chart": CHART}
    assert gv.collect_values(outputs, keys=gv.TERRAFORM_OUTPUT_KEYS, **options) == collect()
    (tmp_path / "registry.json").write_text("{}", encoding="utf-8")
    with pytest.raises(gv.ValuesError, match="image.repository is missing"):
        gv.collect_values(outputs, keys=gv.TERRAFORM_OUTPUT_KEYS, **options)
    units = Path(gv.REPO_ROOT, "aws", "terraform", "components")
    for unit, output in gv.TERRAFORM_OUTPUT_KEYS.values():
        assert f'output "{output}"' in (units / unit / "outputs.tf").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- the two data stores (spec 005)
@pytest.mark.parametrize(
    ("env", "store", "removed"),
    [
        ("dev", "dynamodb", {"ingress.wafAclArn", *gv.POSTGRES_KEYS}),
        ("dev", "postgres", {"ingress.wafAclArn", *gv.DYNAMODB_KEYS}),
        ("prod", "postgres", {"ingress.wafAclArn"}),
    ],
)
def test_each_store_publishes_and_keeps_only_its_own_keys(env: str, store: str, removed: set[str]) -> None:
    outputs = {unit: dict(values) for unit, values in OUTPUTS.items()}
    outputs["history"] = {"TableName": "tb-useast2-oecalc-eks-history-dev"}
    if store == "dynamodb":
        outputs["database"] = {"CursorSecretArn": OUTPUTS["database"]["CursorSecretArn"]}  # nothing else exists
    parameters = {name.replace("/dev/", f"/{env}/"): value for name, value in PARAMETERS.items()}
    values = gv.collect_values(
        FakeSource(outputs, parameters), env=env, config=CONFIG, environ={**ENV, "DATA_STORE": store}, chart=CHART
    )
    ssm = FakeSsm({f"/oecalc/{env}/gitops-values/{key}" for key in gv.PUBLISHED_KEYS})  # everything is there
    gv.publish_values(ssm, env, "oecalc", values, dict.fromkeys(gv.TAG_KEYS, "x"))
    written = {name.rsplit("/", 1)[1] for name in ssm.params}
    deleted = set(gv.PUBLISHED_KEYS) - {name.rsplit("/", 1)[1] for name in ssm.existing}
    assert deleted == removed and not written & removed
    assert written | removed == set(gv.PUBLISHED_KEYS) - (set(gv.DYNAMODB_KEYS) if env == "prod" else set())


def test_the_terraform_path_takes_the_history_table_from_its_unit() -> None:
    table = "tb-useast2-oecalc-eks-history-dev"
    outputs = {**OUTPUTS, "history": {"table_name": table}}
    environ = {**ENV, "DATA_STORE": "dynamodb"}
    values = gv.collect_values(
        FakeSource(outputs, PARAMETERS),
        env="dev",
        config=CONFIG,
        environ=environ,
        chart=CHART,
        history=gv.TERRAFORM_HISTORY_OUTPUT,
    )
    assert values["app.historyTableName"] == table
    components = Path(gv.REPO_ROOT, "aws", "terraform", "components")
    assert 'output "table_name"' in (components / "history" / "outputs.tf").read_text(encoding="utf-8")


def test_the_new_patterns_are_those_of_the_platform_and_a_wrong_store_or_table_is_refused() -> None:
    rules = gv.patterns("oecalc")
    assert rules["app.dataStore"].pattern == "^(dynamodb|postgres)$"
    assert rules["app.historyTableName"].pattern == "^tb-useast2-oecalc-[a-z0-9-]{1,60}$"
    with pytest.raises(gv.ValuesError, match="DATA_STORE"):
        gv.data_store("prod", {"DATA_STORE": "dynamodb"})
    outputs = {**OUTPUTS, "history": {"TableName": "another-table"}}
    with pytest.raises(gv.ValuesError, match="app.historyTableName"):
        collect(FakeSource(outputs, PARAMETERS), environ={**ENV, "DATA_STORE": "dynamodb"})
