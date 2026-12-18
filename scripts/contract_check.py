"""Deployment preflight for the platform contract (spec 003, task M4.2, requirements 4.2 and 4.3).

Before any change set of this repository is created, `require_preflight` reads the contract parameters
`/platform/<env>/...` and stops when one is missing, when the contract version is not compatible, or when the
environment tier disagrees between the platform, the GitHub environment and the parameter file, or when the network
ranges copied into `chart/values-<env>.yaml` (`vpcCidr`, `albCidrs`, `databaseCidrs`) no longer agree with the platform.
After the change set
exists, `require_safe_change_set` reads the `describe-change-set` result and stops on a removal, a replacement, or any
change caused by a contract value (the contract is read at its latest value on every update).

Values of the platform are never printed: messages carry parameter names, stack names and logical ids only.

Exit codes of the command line: 0 passed, 1 preflight or change set refused, 2 usage or file error,
3 the platform parameters could not be read (access or service error; only the error code is printed).

Commands:

    preflight --env dev --github-environment dev     read the contract and compare the tiers
    change-set --env dev --file change-set.json      check a describe-change-set result (JSON file or - for stdin)

The pure logic takes a reader function (name -> value or None). Only `boto3_reader` imports the AWS SDK.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
PARAMETERS_DIR = REPO_ROOT / "aws" / "parameters"
CHART_DIR = REPO_ROOT / "chart"

EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_USAGE = 2
EXIT_ACCESS = 3

ENVIRONMENTS = ("dev", "prod")
REGION_CODE = "useast2"
PLATFORM_CONTEXT = "platform"
PLATFORM_REPOSITORY = "nubesegura-aws-eks-platform"
PLATFORM_PREFIX = "/platform/"
REQUIRED_CONTRACT_VERSION = "1.1.0"

# Contract parameters (relative to /platform/<env>/) that this repository may read, with the platform unit whose stack
# publishes each one (column "Owner stack" of docs/platform-contract.md). `dynamic` values are not listed: they are
# never the input of a resource property of an application stack.
CONTRACT_OWNERS: dict[str, str] = {
    "contract-version": "security",
    "env-type": "security",
    "network/vpc-id": "network",
    "network/private-subnet-ids": "network",
    "network/vpc-cidr": "network",
    "network/public-subnet-cidrs": "network",
    "network/node-security-group-id": "network",
    "cluster/name": "cluster",
    "cluster/node-role-name": "cluster",
    "apps/calculator/namespace": "apps",
    "apps/calculator/ingress-class": "apps",
    "apps/calculator/alb-frontend-security-group-id": "apps",
    "apps/calculator/alb-backend-security-group-id": "apps",
}

ParameterReader = Callable[[str], str | None]
_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


class PreflightError(Exception):
    """The preflight or the change set check found problems; `problems` holds one message per problem."""

    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = list(problems)


@dataclass(frozen=True)
class PreflightPass:
    """Record of a passing preflight for an environment, returned by `require_preflight`. It documents the
    dependency (a function that creates a change set takes one as an argument); it is a convention, not a seal:
    nothing prevents other code from building it."""

    env: str
    contract_version: str


def platform_stack_name(unit: str, env: str) -> str:
    return f"stk-{REGION_CODE}-{PLATFORM_CONTEXT}-{unit}-{env}"


def missing_parameter_message(env: str, relative_name: str) -> str:
    """The text printed when a contract parameter is absent: names the parameter and the stack that publishes it."""
    unit = CONTRACT_OWNERS[relative_name]
    return (
        f"Platform parameter /platform/{env}/{relative_name} is missing: it is published by the platform stack "
        f"{platform_stack_name(unit, env)} ({PLATFORM_REPOSITORY}). Deploy that stack first and run this deployment "
        "again. No value was read or printed."
    )


def contract_messages(env: str, read: Callable[[str], bool]) -> list[str]:
    """Messages for every contract parameter that `read` (name -> found) cannot find; empty when all are present."""
    return [
        missing_parameter_message(env, relative)
        for relative in CONTRACT_OWNERS
        if not read(f"{PLATFORM_PREFIX}{env}/{relative}")
    ]


def _parse_version(text: str) -> tuple[int, int, int] | None:
    match = _VERSION.match(text.strip())
    return (int(match[1]), int(match[2]), int(match[3])) if match else None


def version_message(published: str, required: str = REQUIRED_CONTRACT_VERSION) -> str | None:
    """None when the published contract version is compatible: same major and at least the required minor.

    A higher minor only adds parameters (contract rules), so it is accepted; a major change or an older version is not.
    """
    wanted = _parse_version(required)
    found = _parse_version(published)
    if wanted is None or found is None:
        return f"Platform contract version is not a MAJOR.MINOR.PATCH number; this deployment needs {required}."
    if found[0] != wanted[0] or found[1] < wanted[1]:
        return (
            f"Platform contract version {published.strip()} is not compatible with the version this repository "
            f"reads ({required}): the major version must be equal and the minor at least {wanted[1]}. Update the "
            f"platform ({PLATFORM_REPOSITORY}) or this repository."
        )
    return None


def tier_messages(env: str, platform_tier: str, github_environment: str, parameter_file_tier: str) -> list[str]:
    """Messages when the environment tier is not the same in the four places that name it."""
    sources = {
        "the requested environment": env,
        f"{PLATFORM_PREFIX}{env}/env-type": platform_tier,
        "the GitHub environment": github_environment,
        f"aws/parameters/{env}.json (EnvType)": parameter_file_tier,
    }
    if len(set(sources.values())) == 1:
        return []
    detail = ", ".join(f"{place}: {tier!r}" for place, tier in sources.items())
    return [f"Environment tier mismatch ({detail}). Deploy only when all four are the same."]


def read_parameter_file_tier(env: str, directory: Path = PARAMETERS_DIR) -> str:
    data = json.loads((directory / f"{env}.json").read_text(encoding="utf-8"))
    return str(data["Parameters"]["EnvType"])


def _cidr(value: object) -> ipaddress.IPv4Network | None:
    try:
        return ipaddress.IPv4Network(value.strip()) if isinstance(value, str) else None
    except ValueError:
        return None


def _cidr_set(
    values: Sequence[object],
) -> frozenset[ipaddress.IPv4Network] | None:
    """The ranges of a list, or None when it is empty or one entry is not a CIDR."""
    networks = [_cidr(value) for value in values]
    if not networks or any(network is None for network in networks):
        return None
    return frozenset(network for network in networks if network is not None)


def _chart_list(value: object) -> list[object]:
    return list(value) if isinstance(value, list) else []


def _network_messages(env: str, vpc_text: str | None, public_text: str | None, chart: Mapping[str, Any]) -> list[str]:
    """Equality of the chart network values with the contract; values are never printed (names only).

    The contract publishes the VPC range and the public subnet ranges; it does not publish the database subnet
    ranges, so those can only be checked to sit inside the VPC range and apart from the load balancer ranges.
    """
    source = f"chart/values-{env}.yaml"
    vpc_name = f"/platform/{env}/network/vpc-cidr"
    public_name = f"/platform/{env}/network/public-subnet-cidrs"
    problems: list[str] = []
    chart_vpc = _cidr(chart.get("vpcCidr"))
    chart_alb = _cidr_set(_chart_list(chart.get("albCidrs")))
    chart_database = _cidr_set(_chart_list(chart.get("databaseCidrs")))
    if chart_vpc is None:
        problems.append(f"{source} network.vpcCidr is not a valid CIDR.")
    if chart_alb is None:
        problems.append(f"{source} network.albCidrs is not a valid CIDR list.")
    if chart_database is None:
        problems.append(f"{source} network.databaseCidrs is not a valid CIDR list.")
    published_vpc = None
    if vpc_text is not None:
        published_vpc = _cidr(vpc_text)
        if published_vpc is None:
            problems.append(f"{vpc_name} is not a valid CIDR.")
        elif chart_vpc is not None and chart_vpc != published_vpc:
            problems.append(f"{source} network.vpcCidr differs from {vpc_name}. Align the chart with the platform.")
    if public_text is not None:
        published_public = _cidr_set(public_text.split(","))
        if published_public is None:
            problems.append(f"{public_name} is not a valid CIDR list.")
        elif chart_alb is not None and chart_alb != published_public:
            problems.append(f"{source} network.albCidrs differs from {public_name}. Align the chart with the platform.")
    if (
        chart_database is not None
        and published_vpc is not None
        and not all(network.subnet_of(published_vpc) for network in chart_database)
    ):
        problems.append(f"{source} network.databaseCidrs is not inside {vpc_name}.")
    if (
        chart_database is not None
        and chart_alb is not None
        and any(a.overlaps(b) for a in chart_database for b in chart_alb)
    ):
        problems.append(f"{source} network.databaseCidrs overlaps network.albCidrs.")
    return problems


def _read_chart_network(env: str, directory: Path) -> Mapping[str, Any] | str:
    """The `network` block of the chart values for `env`, or a problem message (type only) when unreadable."""
    try:
        values = yaml.safe_load((directory / f"values-{env}.yaml").read_text(encoding="utf-8"))
        network = values["network"]
        if not isinstance(network, dict):
            raise TypeError("network is not a mapping")
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as error:
        return f"Cannot read the network values of chart/values-{env}.yaml ({type(error).__name__})."
    return network


def network_problems(
    read: ParameterReader,
    env: str,
    chart: Mapping[str, Any] | None = None,
    directory: Path = CHART_DIR,
) -> list[str]:
    """Problems between the chart network values and the contract; an absent parameter is left to the contract check."""
    return _network_problems_of(
        env,
        read(f"{PLATFORM_PREFIX}{env}/network/vpc-cidr"),
        read(f"{PLATFORM_PREFIX}{env}/network/public-subnet-cidrs"),
        chart,
        directory,
    )


def _network_problems_of(
    env: str, vpc_text: str | None, public_text: str | None, chart: Mapping[str, Any] | None, directory: Path
) -> list[str]:
    loaded = chart if chart is not None else _read_chart_network(env, directory)
    if isinstance(loaded, str):
        return [loaded]
    return _network_messages(env, vpc_text, public_text, loaded)


def _check_contract(
    read: ParameterReader, env: str, github_environment: str, parameter_file_tier: str
) -> tuple[list[str], str | None]:
    """The problems of the contract for `env` and the published contract version (each parameter is read once)."""
    values: dict[str, str | None] = {
        relative: read(f"{PLATFORM_PREFIX}{env}/{relative}") for relative in CONTRACT_OWNERS
    }
    problems = contract_messages(env, lambda name: values[name.removeprefix(f"{PLATFORM_PREFIX}{env}/")] is not None)
    version = values["contract-version"]
    if version is not None and (message := version_message(version)) is not None:
        problems.append(message)
    tier = values["env-type"]
    if tier is not None:
        problems.extend(tier_messages(env, tier, github_environment, parameter_file_tier))
    problems.extend(
        _network_problems_of(env, values["network/vpc-cidr"], values["network/public-subnet-cidrs"], None, CHART_DIR)
    )
    return problems, version


def preflight_problems(read: ParameterReader, env: str, github_environment: str, parameter_file_tier: str) -> list[str]:
    """Every problem of the contract for `env`; empty when the preflight passes."""
    return _check_contract(read, env, github_environment, parameter_file_tier)[0]


def require_preflight(
    read: ParameterReader, env: str, github_environment: str, parameter_file_tier: str
) -> PreflightPass:
    """Raise PreflightError unless the contract is complete, compatible and consistent. A change set is created only
    with the returned proof (task M4.5: `cfn_deploy.py` takes a PreflightPass in the function that creates it)."""
    if env not in ENVIRONMENTS:
        raise PreflightError([f"Unknown environment {env!r}; expected one of {', '.join(ENVIRONMENTS)}."])
    problems, version = _check_contract(read, env, github_environment, parameter_file_tier)
    if problems or version is None:
        raise PreflightError(problems)
    return PreflightPass(env=env, contract_version=version)


def contract_parameter_names(parameters: Mapping[str, str]) -> frozenset[str]:
    """Names of the template parameters that take their value from the platform contract (SSM name /platform/...)."""
    return frozenset(name for name, value in parameters.items() if value.startswith(PLATFORM_PREFIX))


def change_set_problems(change_set: Mapping[str, Any], contract_parameters: frozenset[str]) -> list[str]:
    """Problems found in a describe-change-set result: a removal, a replacement (True or Conditional), or a change of
    a resource whose cause is a parameter that the contract feeds (for example VpcId or PrivateSubnetIds)."""
    problems: list[str] = []
    for change in change_set.get("Changes", []):
        resource = change.get("ResourceChange", {})
        logical_id = resource.get("LogicalResourceId", "unknown")
        resource_type = resource.get("ResourceType", "unknown")
        label = f"{logical_id} ({resource_type})"
        if resource.get("Action") == "Remove":
            problems.append(f"Change set removes {label}.")
        if resource.get("Replacement") in ("True", "Conditional"):
            problems.append(f"Change set replaces {label} (Replacement {resource['Replacement']}).")
        causes = sorted(
            {
                str(detail["CausingEntity"])
                for detail in resource.get("Details", [])
                if detail.get("ChangeSource") == "ParameterReference"
                and detail.get("CausingEntity") in contract_parameters
            }
        )
        if causes:
            problems.append(
                f"Change set changes {label} because the platform contract value behind {', '.join(causes)} "
                "changed. Review the platform change first; this deployment does not apply it."
            )
    return problems


def change_set_input_problems(change_set: Mapping[str, Any]) -> list[str]:
    """Problems of the input itself: a describe-change-set result that is still paginated (`NextToken`) or not
    `CREATE_COMPLETE` (for example a FAILED "no changes" set, whose `Changes` is empty) proves nothing."""
    problems: list[str] = []
    status = change_set.get("Status")
    if status != "CREATE_COMPLETE":
        problems.append(f"Change set Status is {status!r}, expected 'CREATE_COMPLETE'; it was not checked.")
    if change_set.get("NextToken"):
        problems.append(
            "Change set result has a NextToken: the input is only the first page. Describe it without --no-paginate."
        )
    return problems


def require_safe_change_set(change_set: Mapping[str, Any], contract_parameters: frozenset[str]) -> None:
    """Raise PreflightError when the change set must not be executed."""
    problems = change_set_input_problems(change_set) + change_set_problems(change_set, contract_parameters)
    if problems:
        raise PreflightError(problems)


def ssm_reader(client: Any) -> ParameterReader:
    """SSM adapter: the value of a parameter, None when it does not exist. Other errors propagate."""
    from botocore.exceptions import ClientError

    def read(name: str) -> str | None:
        try:
            return str(client.get_parameter(Name=name)["Parameter"]["Value"])
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ParameterNotFound":
                return None
            raise

    return read


def boto3_reader(region: str = "us-east-2") -> ParameterReader:
    import boto3

    return ssm_reader(boto3.client("ssm", region_name=region))


def _report(problems: Sequence[str]) -> None:
    for problem in problems:
        print(f"ERROR: {problem}", file=sys.stderr)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Platform contract preflight")
    commands = parser.add_subparsers(dest="command", required=True)
    pre = commands.add_parser("preflight", help="read the contract and compare the environment tiers")
    pre.add_argument("--env", required=True, choices=ENVIRONMENTS)
    pre.add_argument("--github-environment", required=True)
    cs = commands.add_parser("change-set", help="check a describe-change-set result")
    cs.add_argument("--env", required=True, choices=ENVIRONMENTS)
    cs.add_argument("--file", required=True, help="JSON file of describe-change-set, or - for standard input")
    return parser


def _load_change_set(args: argparse.Namespace) -> tuple[dict[str, Any], frozenset[str]]:
    """The change set JSON (a file or stdin) and the contract parameter names; ValueError when it is not an object."""
    raw = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("the change set must be a JSON object")
    parameters = json.loads((PARAMETERS_DIR / f"{args.env}.json").read_text(encoding="utf-8"))["Parameters"]
    return data, contract_parameter_names(parameters)


def _run_preflight(args: argparse.Namespace, reader: ParameterReader | None) -> int:
    try:
        tier = read_parameter_file_tier(args.env)
    except (OSError, ValueError, KeyError) as error:
        return _usage_error(error)
    try:
        proof = require_preflight(
            reader if reader is not None else boto3_reader(), args.env, args.github_environment, tier
        )
    except PreflightError as failure:
        _report(failure.problems)
        return EXIT_REFUSED
    except Exception as error:  # any SDK failure: print the code only, never the message
        code = getattr(error, "response", {}).get("Error", {}).get("Code", type(error).__name__)
        print(f"ERROR: the platform parameters could not be read ({code}).", file=sys.stderr)
        return EXIT_ACCESS
    print(f"Platform contract {proof.contract_version} is complete for {proof.env}.")
    return EXIT_OK


def _run_change_set(args: argparse.Namespace) -> int:
    try:
        data, contract_parameters = _load_change_set(args)
    except (OSError, ValueError, KeyError) as error:
        return _usage_error(error)
    try:
        require_safe_change_set(data, contract_parameters)
    except PreflightError as failure:
        _report(failure.problems)
        return EXIT_REFUSED
    print("Change set has no removal, replacement or contract-driven change.")
    return EXIT_OK


def _usage_error(error: Exception) -> int:
    print(f"ERROR: cannot read the input ({type(error).__name__}).", file=sys.stderr)
    return EXIT_USAGE


def main(argv: Sequence[str] | None = None, reader: ParameterReader | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "preflight":
        return _run_preflight(args, reader)
    return _run_change_set(args)


if __name__ == "__main__":
    sys.exit(main())
