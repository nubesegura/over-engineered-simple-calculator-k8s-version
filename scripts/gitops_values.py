#!/usr/bin/env python3
"""Publish the chart values of the calculator for the platform registration (spec 003, task M4.5).

The calculator is deployed by Argo CD from the chart of this repository. The values of that chart that exist only
after the stacks are deployed (ARNs, endpoints, ids) never go to Git: this script writes them to the Parameter Store
under `/<context>/<env>/gitops-values/<chart key>`, from where the registration of the platform (`register-app`) reads
them, checks each one against the pattern of the registration file and hands them to the Application.

Commands:

    publish --env dev [--outputs-dir DIR]
                          read the stack outputs (or, on the Terraform path, the `terragrunt output -json` files of
                          DIR, one per unit) and the platform parameters, check every value, write the parameters
                          (standard tier, String, the five tags); prints names, never values
    delete  --env dev     remove the parameters (an absent one is not an error); used by the destroy

Values and where they come from:

* stack outputs of this repository: image repository, topic, secrets, database endpoints, queue, buckets;
* `ingress.securityGroupId`: the frontend security group that the platform created for the load balancer of this
  application, `/platform/<env>/apps/calculator/alb-frontend-security-group-id`. The platform registration stops when
  it is not the one it owns. The backend group (`ingress.backendSecurityGroupId`) is not published: the platform passes
  it to the chart as a Helm parameter (owner decision H-2, 2026-12-16);
* the certificate (`/<context>/<env>/api-certificate-arn`, published by the shared edge) and, in prod, the web ACL
  named by `WafAclParameterName`;
* the data store (environment variable DATA_STORE: postgres, the default, or dynamodb in dev only): dynamodb adds
  `app.dataStore` and `app.historyTableName` (output of the history stack), and the values of PostgreSQL are neither
  read nor kept; postgres publishes what it always did and, in dev, removes those two keys;
* `app.allowedOrigin` from `WebOrigin` of the parameter file; the Cognito ids from the environment variables
  COGNITO_USER_POOL_ID and COGNITO_APP_CLIENT_ID (GitHub variables, not secrets).

The chart must agree with the contract before anything is written: its namespace and its ingress class are the ones
the platform published for this application (a different namespace would break the Pod Identity associations).

Exit codes: 0 done, 1 refused (a value is missing or has an unexpected format; nothing is written), 2 usage error,
3 an AWS call failed (only the error code is printed).

The patterns below repeat the allowlist of the calculator in `aws/registrations/<env>.json` of the platform
repository, so a wrong value is refused here, with its key, and not by the registration later. The registration also
refuses a key it does not list, so every published key must be in that list.

The pure logic takes a source and a Parameter Store client (any object with the boto3 methods used); only
`make_clients` imports the AWS SDK.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
STACKS_FILE = REPO_ROOT / "aws" / "templates" / "stacks.json"
PARAMETERS_DIR = REPO_ROOT / "aws" / "parameters"
CHART_VALUES = REPO_ROOT / "chart" / "values.yaml"

EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_USAGE = 2
EXIT_ACCESS = 3

ENVIRONMENTS = ("dev", "prod")
DEFAULT_REGION = "us-east-2"
_REGION = re.compile(r"^[a-z]{2}(-[a-z]+)+-[0-9]$")
VALUES_SEGMENT = "gitops-values"
APP = "calculator"
PLATFORM_APP = f"/platform/{{env}}/apps/{APP}"
TAG_KEYS = ("team-owner", "project-name", "app-name", "repo-name")
TAG_ENVIRONMENT_KEYS = ("TAG_TEAM_OWNER", "TAG_PROJECT_NAME", "TAG_APP_NAME", "TAG_REPO_NAME")
# What the platform refuses in a published value (it goes through a JSON file into the chart, never through a shell)
FORBIDDEN = re.compile(r"[,{}\[\]=\\'\"\r\n]")
_CONTEXT = re.compile(r"^[a-z0-9]{2,20}$")

# chart key -> (stack unit, output name); read from the stacks of this repository
OUTPUT_KEYS: dict[str, tuple[str, str]] = {
    "image.repository": ("registry", "RepositoryUri"),
    "app.alertsTopicArn": ("security", "AlertsTopicArn"),
    "app.appSecretArn": ("database", "AppSecretArn"),
    "app.masterSecretArn": ("database", "MasterSecretArn"),
    "cursor.secretArn": ("database", "CursorSecretArn"),
    "app.dbHost": ("database", "ProxyEndpoint"),
    "app.dbInstanceHost": ("database", "EndpointAddress"),
    "app.dbName": ("database", "DbName"),
    "ingest.queueUrl": ("storage", "IngestQueueUrl"),
    "ingest.bucketName": ("storage", "IngestBucketName"),
}
# The same chart keys from the units of the Terraform path (design delta of spec 004, section 4)
TERRAFORM_OUTPUT_KEYS: dict[str, tuple[str, str]] = {
    "image.repository": ("registry", "repository_url"),
    "app.alertsTopicArn": ("security", "alerts_topic_arn"),
    "app.appSecretArn": ("security", "app_secret_arn"),
    "app.masterSecretArn": ("database", "master_secret_arn"),
    "cursor.secretArn": ("security", "cursor_secret_arn"),
    "app.dbHost": ("database", "proxy_endpoint"),
    "app.dbInstanceHost": ("database", "address"),
    "app.dbName": ("database", "db_name"),
    "ingest.queueUrl": ("storage", "ingest_queue_url"),
    "ingest.bucketName": ("storage", "ingest_bucket_name"),
}
# The history table (dynamodb only): stack output, unit output
HISTORY_OUTPUT, TERRAFORM_HISTORY_OUTPUT = ("history", "TableName"), ("history", "table_name")
# Chart keys that exist only with one data store
POSTGRES_KEYS = ("app.appSecretArn", "app.masterSecretArn", "app.dbHost", "app.dbInstanceHost", "app.dbName")
DYNAMODB_KEYS = ("app.dataStore", "app.historyTableName")
POSTGRES, DYNAMODB = "postgres", "dynamodb"
PUBLISHED_KEYS: tuple[str, ...] = (
    *OUTPUT_KEYS,
    *DYNAMODB_KEYS,
    "app.allowedOrigin",
    "ingress.certificateArn",
    "ingress.securityGroupId",
    "ingress.wafAclArn",
    "auth.userPoolId",
    "auth.appClientId",
)
OPTIONAL_KEYS = frozenset({"ingress.wafAclArn"})


class ValuesError(Exception):
    """A refusal with a message that is safe to print: keys, names and rules, never a value."""


class UsageError(ValuesError):
    """A bad argument: reported with the usage exit code."""


class ValueSource(Protocol):
    def output(self, unit: str, key: str) -> str | None: ...

    def parameter(self, name: str) -> str | None: ...


@dataclass(frozen=True)
class Clients:
    ssm: Any
    source: ValueSource


def patterns(context: str, region: str = DEFAULT_REGION) -> dict[str, re.Pattern[str]]:
    """The format of every value, as the registration of the platform checks it (account, context and region)."""
    name = re.escape(context)
    zone = re.escape(region)
    compact = re.escape(region.replace("-", ""))
    secret = rf"^arn:aws:secretsmanager:{zone}:[0-9]{{12}}:secret:[A-Za-z0-9/_+@.-]*{name}[A-Za-z0-9/_+@.-]*$"
    # Master secret that RDS manages (ManageMasterUserPassword): AWS names it rds!db-<uuid>, so the pattern cannot
    # name the application; the migrate role may only read the ARN that the database stack published
    uuid = "-".join(f"[0-9a-f]{{{size}}}" for size in (8, 4, 4, 4, 12))
    master = rf"^arn:aws:secretsmanager:{zone}:[0-9]{{12}}:secret:rds!db-{uuid}-[A-Za-z0-9]{{6}}$"
    host = r"^[a-z0-9.-]+\.rds\.amazonaws\.com$"
    bucket = rf"^bckt-{compact}-{name}-[a-z0-9-]{{1,40}}$"
    text = {
        "image.repository": rf"^[0-9]{{12}}\.dkr\.ecr\.{zone}\.amazonaws\.com/ecr-{compact}-{name}-[a-z0-9-]{{1,60}}$",
        "app.alertsTopicArn": rf"^arn:aws:sns:{zone}:[0-9]{{12}}:[a-z0-9-]+-{name}-[a-z0-9-]+$",
        "app.appSecretArn": secret,
        "app.masterSecretArn": master,
        "cursor.secretArn": secret,
        "app.dbHost": host,
        "app.dbInstanceHost": host,
        "app.dbName": r"^[a-z][a-z0-9_]{0,62}$",
        "app.allowedOrigin": r"^https://[a-z0-9.-]+$",
        "ingress.certificateArn": rf"^arn:aws:acm:{zone}:[0-9]{{12}}:certificate/[0-9a-f-]{{36}}$",
        "ingress.securityGroupId": r"^sg-[0-9a-f]{8,17}$",
        "ingress.wafAclArn": (
            rf"^arn:aws:wafv2:{zone}:[0-9]{{12}}:regional/webacl/[A-Za-z0-9_-]*{name}[A-Za-z0-9_-]*/[0-9a-f-]{{36}}$"
        ),
        "auth.userPoolId": rf"^{zone}_[A-Za-z0-9]{{9}}$",
        "auth.appClientId": r"^[a-z0-9]{20,40}$",
        "ingest.queueUrl": rf"^https://sqs\.{zone}\.amazonaws\.com/[0-9]{{12}}/[A-Za-z0-9_-]*{name}[A-Za-z0-9_-]*$",
        "ingest.bucketName": bucket,
        "app.dataStore": r"^(dynamodb|postgres)$",
        "app.historyTableName": rf"^tb-{compact}-{name}-[a-z0-9-]{{1,60}}$",
    }
    return {key: re.compile(value) for key, value in text.items()}


def _checked(key: str, value: str, rules: Mapping[str, re.Pattern[str]]) -> str:
    if FORBIDDEN.search(value) or not rules[key].fullmatch(value):
        raise ValuesError(f"value {key} has an unexpected format (the value is not printed)")
    return value


def _contract_value(source: ValueSource, env: str, leaf: str) -> str:
    name = f"{PLATFORM_APP.format(env=env)}/{leaf}"
    value = source.parameter(name)
    if not value:
        raise ValuesError(f"platform parameter {name} is missing: deploy the platform apps stack first")
    return value


def check_chart_against_contract(source: ValueSource, env: str, chart: Mapping[str, Any]) -> None:
    """The namespace and the ingress class of the chart are the ones the platform published for this application."""
    namespace = _contract_value(source, env, "namespace")
    if chart.get("namespace", {}).get("name") != namespace:
        raise ValuesError(
            "the namespace of chart/values.yaml differs from the one the platform registered "
            f"(/platform/{env}/apps/{APP}/namespace); the Pod Identity associations use the registered one"
        )
    if chart.get("ingress", {}).get("className") != _contract_value(source, env, "ingress-class"):
        raise ValuesError(
            f"the ingress class of chart/values.yaml differs from /platform/{env}/apps/{APP}/ingress-class"
        )


def data_store(env: str, environ: Mapping[str, str]) -> str:
    store = environ.get("DATA_STORE", "").strip() or POSTGRES
    if store not in (POSTGRES, DYNAMODB) or (store == DYNAMODB and env != "dev"):
        raise ValuesError("DATA_STORE must be postgres, or dynamodb in dev only")
    return store


def collect_values(
    source: ValueSource,
    *,
    env: str,
    config: Mapping[str, Any],
    environ: Mapping[str, str],
    chart: Mapping[str, Any],
    keys: Mapping[str, tuple[str, str]] = OUTPUT_KEYS,
    history: tuple[str, str] = HISTORY_OUTPUT,
) -> dict[str, str]:
    """Every chart value of this deployment, each one checked; ValuesError names the first problem."""
    parameters = config["Parameters"]
    context = str(parameters["Context"])
    region = environ.get("AWS_REGION") or DEFAULT_REGION
    if not _REGION.fullmatch(region):
        raise ValuesError("the region (AWS_REGION) has an unexpected format")
    rules = patterns(context, region)
    check_chart_against_contract(source, env, chart)
    values: dict[str, str] = {}
    if data_store(env, environ) == DYNAMODB:
        keys = {key: value for key, value in keys.items() if key not in POSTGRES_KEYS}
        keys = {**keys, "app.historyTableName": history}
        values["app.dataStore"] = DYNAMODB
    for key, (unit, output) in keys.items():
        found = source.output(unit, output)
        if not found:
            raise ValuesError(f"value {key} is missing (output {output} of the {unit} stack)")
        values[key] = _checked(key, found, rules)
    values["app.allowedOrigin"] = _checked("app.allowedOrigin", str(parameters.get("WebOrigin", "")), rules)
    certificate = f"/{context}/{env}/api-certificate-arn"
    shared = source.parameter(certificate)
    if not shared:
        raise ValuesError(f"value ingress.certificateArn is missing (SSM parameter {certificate})")
    values["ingress.certificateArn"] = _checked("ingress.certificateArn", shared, rules)
    values["ingress.securityGroupId"] = _checked(
        "ingress.securityGroupId", _contract_value(source, env, "alb-frontend-security-group-id"), rules
    )
    waf_parameter = str(parameters.get("WafAclParameterName", ""))
    if waf_parameter:
        acl = source.parameter(waf_parameter)
        if not acl:
            raise ValuesError(f"value ingress.wafAclArn is missing (SSM parameter {waf_parameter})")
        values["ingress.wafAclArn"] = _checked("ingress.wafAclArn", acl, rules)
    for key, variable in (("auth.userPoolId", "COGNITO_USER_POOL_ID"), ("auth.appClientId", "COGNITO_APP_CLIENT_ID")):
        if not environ.get(variable):
            raise ValuesError(f"variable {variable} is not set (value {key})")
        values[key] = _checked(key, environ[variable], rules)
    return values


def _check_target(env: str, context: str) -> str:
    if env not in ENVIRONMENTS:
        raise ValuesError("the environment must be dev or prod")
    if not _CONTEXT.fullmatch(context):
        raise ValuesError("the context has an unexpected format")
    return f"/{context}/{env}/{VALUES_SEGMENT}"


def publish_values(ssm: Any, env: str, context: str, values: Mapping[str, str], tags: Mapping[str, str]) -> list[str]:
    """Write each value as a standard String parameter with the five tags; returns the parameter names."""
    base = _check_target(env, context)
    missing = [key for key in TAG_KEYS if not tags.get(key)]
    if missing:
        raise ValuesError(f"missing tag values: {', '.join(missing)}")
    tag_list = [{"Key": key, "Value": tags[key]} for key in TAG_KEYS] + [{"Key": "env-type", "Value": env}]
    written = []
    for key, value in values.items():
        name = f"{base}/{key}"
        ssm.put_parameter(
            Name=name, Value=value, Type="String", Overwrite=True, Description=f"Chart value {key} of the calculator"
        )
        ssm.add_tags_to_resource(ResourceType="Parameter", ResourceId=name, Tags=tag_list)
        written.append(name)
    _remove_stale_values(ssm, env, base, values)
    return written


def _remove_stale_values(ssm: Any, env: str, base: str, values: Mapping[str, str]) -> None:
    """A value that is no longer configured, or that belongs to the other data store, must not stay behind: the
    registration would keep applying it. Prod has one data store, so only its optional values are looked at."""
    stale = set(OPTIONAL_KEYS)
    if env == "dev":
        stale.update(POSTGRES_KEYS if "app.dataStore" in values else DYNAMODB_KEYS)
    for key in sorted(stale - values.keys()):
        try:
            ssm.delete_parameter(Name=f"{base}/{key}")
        except ssm.exceptions.ParameterNotFound:
            continue


def delete_values(ssm: Any, env: str, context: str) -> int:
    """Delete every parameter this script can publish; returns how many existed."""
    base = _check_target(env, context)
    removed = 0
    for key in PUBLISHED_KEYS:
        try:
            ssm.delete_parameter(Name=f"{base}/{key}")
            removed += 1
        except ssm.exceptions.ParameterNotFound:
            continue
    return removed


class AwsSource:
    """Stack outputs and parameters read through boto3 clients (stack names come from stacks.json)."""

    def __init__(self, cloudformation: Any, ssm: Any, stacks: Mapping[str, str]) -> None:
        self._cloudformation = cloudformation
        self._ssm = ssm
        self._stacks = dict(stacks)

    def output(self, unit: str, key: str) -> str | None:
        stack = self._cloudformation.describe_stacks(StackName=self._stacks[unit])["Stacks"][0]
        for item in stack.get("Outputs", []):
            if item["OutputKey"] == key:
                return str(item["OutputValue"])
        return None

    def parameter(self, name: str) -> str | None:
        try:
            return str(self._ssm.get_parameter(Name=name)["Parameter"]["Value"])
        except Exception as error:
            if _error_code(error) == "ParameterNotFound":
                return None
            raise


class OutputsSource:
    """Outputs of the Terraform units from the files that the tf-units action leaves; parameters as usual."""

    def __init__(self, directory: Path, parameters: ValueSource) -> None:
        self._directory = directory
        self._parameters = parameters

    def output(self, unit: str, key: str) -> str | None:
        data = json.loads((self._directory / f"{unit}.json").read_text(encoding="utf-8"))
        value = data.get(key, {}).get("value")
        return None if value is None else str(value)

    def parameter(self, name: str) -> str | None:
        return self._parameters.parameter(name)


def _error_code(error: Exception) -> str:
    """The AWS error code of a botocore ClientError (duck typed: no SDK import), else the exception class name."""
    response = getattr(error, "response", None)
    if isinstance(response, dict):
        code = response.get("Error", {}).get("Code")
        if code:
            return str(code)
    return type(error).__name__


def stacks_of(env: str) -> dict[str, str]:
    data = json.loads(STACKS_FILE.read_text(encoding="utf-8"))
    entries = [*data["environments"][env], *data.get("keptStacks", {}).get(env, [])]
    return {entry["unit"]: entry["stack"] for entry in entries}


def make_clients(env: str, region: str) -> Clients:
    import boto3  # imported here: the logic above is tested with fakes

    ssm = boto3.client("ssm", region_name=region)
    cloudformation = boto3.client("cloudformation", region_name=region)
    return Clients(ssm=ssm, source=AwsSource(cloudformation, ssm, stacks_of(env)))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("publish", "delete"):
        command = sub.add_parser(name)
        command.add_argument("--env", required=True, choices=ENVIRONMENTS)
        if name == "publish":
            command.add_argument("--outputs-dir", type=Path, help="Terraform path: folder of the unit outputs")
    return parser


def main(
    argv: Sequence[str] | None = None,
    clients: Clients | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    args = _parser().parse_args(argv)
    env_vars = os.environ if environ is None else environ
    try:
        config = json.loads((PARAMETERS_DIR / f"{args.env}.json").read_text(encoding="utf-8"))
        context = str(config["Parameters"]["Context"])
        active = clients or make_clients(args.env, env_vars.get("AWS_REGION") or DEFAULT_REGION)
        if args.command == "publish":
            chart = yaml.safe_load(CHART_VALUES.read_text(encoding="utf-8"))
            source, keys, history = active.source, OUTPUT_KEYS, HISTORY_OUTPUT
            if args.outputs_dir:
                source, keys = OutputsSource(args.outputs_dir, active.source), TERRAFORM_OUTPUT_KEYS
                history = TERRAFORM_HISTORY_OUTPUT
            values = collect_values(
                source, env=args.env, config=config, environ=env_vars, chart=chart, keys=keys, history=history
            )
            tags = dict(zip(TAG_KEYS, (env_vars.get(k, "") for k in TAG_ENVIRONMENT_KEYS), strict=True))
            for name in publish_values(active.ssm, args.env, context, values, tags):
                print(f"Published {name}")
        else:
            removed = delete_values(active.ssm, args.env, context)
            print(f"Chart values removed ({removed} of {len(PUBLISHED_KEYS)} parameters existed).")
    except ValuesError as error:
        print(f"gitops_values: {error}", file=sys.stderr)
        return EXIT_USAGE if isinstance(error, UsageError) else EXIT_REFUSED
    except (OSError, ValueError, KeyError) as error:
        print(f"gitops_values: cannot read the input files ({type(error).__name__}).", file=sys.stderr)
        return EXIT_USAGE
    except Exception as error:  # any SDK failure: print the code only, never the message (it can carry ARNs)
        print(f"gitops_values: the AWS call failed ({_error_code(error)}).", file=sys.stderr)
        return EXIT_ACCESS
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
