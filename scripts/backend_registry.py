#!/usr/bin/env python3
"""Backend registration and load balancer cleanup of the calculator (spec 003, task M4.4, requirements 8.2 and 8.3).

The calculator owns its Application Load Balancer (created by its Ingress). The shared API edge (the
`shared-resources` repository) reads where the backend is from two SSM parameters:

    /<context>/<env>/api-backends/eks/dns-name
    /<context>/<env>/api-backends/eks/hosted-zone-id

Commands:

    publish --env dev --context oecalc --dns-name HOST   write both parameters (tagged) and print the redeploy reminder
    publish --env dev --context oecalc --repo-name NAME  the same, with the address of the one active load balancer
                                                          tagged with the repository name (waits for it to be active)
    deregister --env dev --context oecalc                 delete both parameters; an absent one is not an error
    wait-gone --env dev --repo-name NAME [--timeout S]    wait until no load balancer and no target group tagged with
                                                          the repository name exists; run before the platform is touched

Exit codes: 0 done, 1 refused or the wait ended with something left, 2 usage error (bad or empty argument),
3 an AWS call failed (only the error code is printed).

wait-gone finds the application's resources by the tag `repo-name` (REPO_TAG_KEY) whose value is the --repo-name
argument. The tag is stamped on the load balancer by the platform's IngressClassParams, not by this chart: the value the
platform stamps must be this repository's name, which the deployment integration check has to prove on a real load
balancer. An empty --repo-name is refused (it would match nothing and report a false "gone").

Nothing printed here is a value read from AWS: only names and counts. The pure logic takes clients (any object with
the boto3 methods used below); only `make_clients` imports the AWS SDK.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_USAGE = 2
EXIT_ACCESS = 3

ENVIRONMENTS = ("dev", "prod")
BACKEND_SEGMENT = "api-backends/eks"
LEAVES = ("dns-name", "hosted-zone-id")
TAG_ENVIRONMENT_KEYS = ("TAG_TEAM_OWNER", "TAG_PROJECT_NAME", "TAG_APP_NAME", "TAG_REPO_NAME")
REPO_TAG_KEY = "repo-name"  # tag of the load balancer and target groups that wait-gone matches
TAG_KEYS = ("team-owner", "project-name", "app-name", REPO_TAG_KEY)
NOT_FOUND_CODES = frozenset({"LoadBalancerNotFound", "TargetGroupNotFound"})

DEFAULT_TIMEOUT_SECONDS = 900
DEFAULT_POLL_SECONDS = 15
MAX_POLLS = 500  # hard bound of the wait loop, whatever the arguments say

REMINDER = (
    "NEXT STEP: the load balancer address is new. Deploy shared-resources again (Deploy DEV there, or wait for its "
    "daily drift check) so that Route 53 reads the registration."
)
DEREGISTER_REMINDER = (
    "NEXT STEP: deploy shared-resources again so that Route 53 stops reading the registration, and set "
    "API_WEIGHT_EKS to 0."
)

_DNS_NAME = re.compile(r"^[A-Za-z0-9.-]{1,253}$")
_ZONE_ID = re.compile(r"^Z[A-Z0-9]{1,31}$")
_CONTEXT = re.compile(r"^[a-z0-9]{2,20}$")
_REPO_NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


class RegistryError(Exception):
    """A refusal with a message that is safe to print (names and counts only)."""


class UsageError(RegistryError):
    """A bad argument: reported with the usage exit code."""


def _error_code(error: Exception) -> str:
    """The AWS error code of a botocore ClientError (duck typed: no SDK import), else the exception class name."""
    response = getattr(error, "response", None)
    if isinstance(response, dict):
        code = response.get("Error", {}).get("Code")
        if code:
            return str(code)
    return type(error).__name__


@dataclass(frozen=True)
class Clients:
    ssm: Any
    elbv2: Any


def registry_path(context: str, env: str) -> str:
    return f"/{context}/{env}/{BACKEND_SEGMENT}"


def _check_inputs(context: str, env: str) -> None:
    if env not in ENVIRONMENTS:
        raise UsageError("the environment must be dev or prod")
    if not _CONTEXT.fullmatch(context):
        raise UsageError("the context has an unexpected format")


def hosted_zone_id(elbv2: Any, dns_name: str) -> str:
    """Canonical hosted zone id of the load balancer that answers on `dns_name`."""
    if not _DNS_NAME.fullmatch(dns_name):
        raise RegistryError("the load balancer address has an unexpected format; nothing was registered")
    pages = elbv2.get_paginator("describe_load_balancers").paginate()
    for page in pages:
        for balancer in page.get("LoadBalancers", []):
            if balancer.get("DNSName") == dns_name:
                zone = str(balancer.get("CanonicalHostedZoneId", ""))
                if not _ZONE_ID.fullmatch(zone):
                    raise RegistryError("the canonical hosted zone id has an unexpected format")
                return zone
    raise RegistryError("no load balancer matches the ingress address; nothing was registered")


def registration_tags(env: str, tags: Mapping[str, str]) -> list[dict[str, str]]:
    missing = [key for key in TAG_KEYS if not tags.get(key)]
    if missing:
        raise RegistryError(f"missing tag values: {', '.join(missing)}")
    return [{"Key": key, "Value": tags[key]} for key in TAG_KEYS] + [{"Key": "env-type", "Value": env}]


def publish_backend(clients: Clients, env: str, context: str, dns_name: str, tags: Mapping[str, str]) -> list[str]:
    """Write the DNS name and hosted zone id of the calculator load balancer; returns the parameter names."""
    _check_inputs(context, env)
    zone = hosted_zone_id(clients.elbv2, dns_name)
    tag_list = registration_tags(env, tags)
    base = registry_path(context, env)
    written = []
    for leaf, value, description in (
        ("dns-name", dns_name, "DNS name of the EKS API load balancer"),
        ("hosted-zone-id", zone, "Canonical hosted zone id of the EKS API load balancer"),
    ):
        name = f"{base}/{leaf}"
        clients.ssm.put_parameter(Name=name, Value=value, Type="String", Overwrite=True, Description=description)
        clients.ssm.add_tags_to_resource(ResourceType="Parameter", ResourceId=name, Tags=tag_list)
        written.append(name)
    return written


def deregister_backend(clients: Clients, env: str, context: str) -> int:
    """Delete both parameters; returns how many existed (an absent parameter is not an error)."""
    _check_inputs(context, env)
    removed = 0
    for leaf in LEAVES:
        try:
            clients.ssm.delete_parameter(Name=f"{registry_path(context, env)}/{leaf}")
            removed += 1
        except clients.ssm.exceptions.ParameterNotFound:
            continue
    return removed


def _describe_tags(client: Any, arns: list[str]) -> list[dict[str, Any]]:
    """Tag descriptions of `arns`; a resource deleted since it was listed is skipped (it is gone, which is the goal)."""
    try:
        return list(client.describe_tags(ResourceArns=arns).get("TagDescriptions", []))
    except Exception as error:
        if _error_code(error) not in NOT_FOUND_CODES:
            raise
        if len(arns) == 1:
            return []
        return [entry for arn in arns for entry in _describe_tags(client, [arn])]


def _tags_of(client: Any, arns: list[str]) -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    for start in range(0, len(arns), 20):  # describe_tags takes at most 20 ARNs
        for entry in _describe_tags(client, arns[start : start + 20]):
            found[entry["ResourceArn"]] = {t["Key"]: t["Value"] for t in entry.get("Tags", [])}
    return found


def _owned(client: Any, method: str, list_key: str, arn_key: str, name_key: str, repo_name: str) -> list[str]:
    arns, names = [], {}
    for page in client.get_paginator(method).paginate():
        for item in page.get(list_key, []):
            arns.append(item[arn_key])
            names[item[arn_key]] = item.get(name_key, "")
    tags = _tags_of(client, arns)
    return sorted(names[arn] for arn in arns if tags.get(arn, {}).get(REPO_TAG_KEY) == repo_name)


def leftovers(elbv2: Any, repo_name: str) -> list[str]:
    """Load balancers and target groups tagged with the repository name (labels only, never ARNs)."""
    balancers = _owned(
        elbv2, "describe_load_balancers", "LoadBalancers", "LoadBalancerArn", "LoadBalancerName", repo_name
    )
    groups = _owned(elbv2, "describe_target_groups", "TargetGroups", "TargetGroupArn", "TargetGroupName", repo_name)
    return [f"load balancer {n}" for n in balancers] + [f"target group {n}" for n in groups]


def _check_repo_name(repo_name: str) -> None:
    if not repo_name:
        raise UsageError("the repository name is empty; nothing would match and the wait would pass by mistake")
    if not _REPO_NAME.fullmatch(repo_name):
        raise UsageError("the repository name has an unexpected format")


def _active_dns_names(elbv2: Any, repo_name: str) -> list[str]:
    """DNS names of the active load balancers tagged with the repository name, and how many carry the tag."""
    balancers: dict[str, dict[str, Any]] = {}
    for page in elbv2.get_paginator("describe_load_balancers").paginate():
        for item in page.get("LoadBalancers", []):
            balancers[item["LoadBalancerArn"]] = item
    tags = _tags_of(elbv2, list(balancers))
    mine = [item for arn, item in balancers.items() if tags.get(arn, {}).get(REPO_TAG_KEY) == repo_name]
    if len(mine) > 1:
        raise RegistryError(f"{len(mine)} load balancers carry the tag {REPO_TAG_KEY}={repo_name}; expected one")
    return [str(item["DNSName"]) for item in mine if item.get("State", {}).get("Code") == "active"]


def find_balancer_dns_name(
    elbv2: Any,
    repo_name: str,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    poll_seconds: int = DEFAULT_POLL_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """DNS name of the one active load balancer of the application; waits (bounded) until it exists and is active."""
    _check_repo_name(repo_name)
    polls = max(1, min(timeout_seconds // max(poll_seconds, 1) + 1, MAX_POLLS))
    for attempt in range(polls):
        found = _active_dns_names(elbv2, repo_name)
        if found:
            return found[0]
        if attempt < polls - 1:
            sleep(poll_seconds)
    raise RegistryError(
        f"no active load balancer of the application after {(polls - 1) * poll_seconds} seconds: it exists only after "
        "the platform registered the application; once it did, re-run only this failed job (no new image is built)"
    )


def wait_until_gone(
    elbv2: Any,
    repo_name: str,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    poll_seconds: int = DEFAULT_POLL_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Poll until nothing is left; raise RegistryError with the remaining names when the time or poll limit is hit."""
    _check_repo_name(repo_name)
    polls = max(1, min(timeout_seconds // max(poll_seconds, 1) + 1, MAX_POLLS))
    left: list[str] = []
    for attempt in range(polls):
        left = leftovers(elbv2, repo_name)
        if not left:
            return
        if attempt < polls - 1:
            sleep(poll_seconds)
    raise RegistryError(f"still present after {(polls - 1) * poll_seconds} seconds: {', '.join(left)}")


def make_clients(region: str) -> Clients:
    import boto3  # imported here: the logic above is tested with fakes

    return Clients(ssm=boto3.client("ssm", region_name=region), elbv2=boto3.client("elbv2", region_name=region))


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a whole number") from None
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("publish", "deregister"):
        command = sub.add_parser(name)
        command.add_argument("--env", required=True)
        command.add_argument("--context", required=True)
    source = sub.choices["publish"].add_mutually_exclusive_group(required=True)
    source.add_argument("--dns-name")
    source.add_argument("--repo-name")
    sub.choices["publish"].add_argument("--timeout", type=_positive_int, default=DEFAULT_TIMEOUT_SECONDS)
    sub.choices["publish"].add_argument("--poll", type=_positive_int, default=DEFAULT_POLL_SECONDS)
    wait = sub.add_parser("wait-gone")
    wait.add_argument("--env", required=True, choices=ENVIRONMENTS)
    wait.add_argument("--repo-name", required=True)
    wait.add_argument("--timeout", type=_positive_int, default=DEFAULT_TIMEOUT_SECONDS)
    wait.add_argument("--poll", type=_positive_int, default=DEFAULT_POLL_SECONDS)
    return parser


def main(
    argv: Sequence[str] | None = None,
    clients: Clients | None = None,
    environ: Mapping[str, str] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    args = _parser().parse_args(argv)
    env_vars = os.environ if environ is None else environ
    region = env_vars.get("AWS_REGION", "us-east-2")
    try:
        active = clients or make_clients(region)
        if args.command == "publish":
            tags = dict(zip(TAG_KEYS, (env_vars.get(k, "") for k in TAG_ENVIRONMENT_KEYS), strict=True))
            dns_name = args.dns_name or find_balancer_dns_name(
                active.elbv2, args.repo_name, args.timeout, args.poll, sleep
            )
            for name in publish_backend(active, args.env, args.context, dns_name, tags):
                print(f"Registered {name}")
            print(REMINDER)
        elif args.command == "deregister":
            removed = deregister_backend(active, args.env, args.context)
            print(f"Registration removed ({removed} of {len(LEAVES)} parameters existed).")
            print(DEREGISTER_REMINDER)
        else:
            wait_until_gone(active.elbv2, args.repo_name, args.timeout, args.poll, sleep)
            print("No load balancer and no target group of the application is left")
    except RegistryError as error:
        print(f"backend_registry: {error}", file=sys.stderr)
        return EXIT_USAGE if isinstance(error, UsageError) else EXIT_REFUSED
    except Exception as error:  # any SDK failure: print the code only, never the message (it can carry ARNs)
        print(f"backend_registry: the AWS call failed ({_error_code(error)}).", file=sys.stderr)
        return EXIT_ACCESS
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
