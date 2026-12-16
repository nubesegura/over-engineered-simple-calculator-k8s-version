#!/usr/bin/env python3
"""Find the alarm dimensions that only exist after the Argo CD sync (task 5.5, requirement 13.3; spec 003, M4.5).

The application load balancer and the target groups are created by the AWS Load Balancer Controller of the platform
from the Ingress objects of the chart, so their generated names are unknown to the templates. This script finds them by
tag and prints them as parameters of aws/templates/alarms.yaml, so every deployment passes the dimensions of the load
balancer that exists now (a recreated environment needs no manual edit):

* load balancer and target groups: tag `repo-name` (the platform stamps the repository name on every load balancer of
  an application with its ingress class parameters), read with resourcegroupstaggingapi get-resources (read-only);
  a target group belongs to a workload when its `ingress.k8s.aws/resource` tag names the authenticated Ingress and the
  service (`<namespace>/<ingress>-<service>:<port>`).

The node group and its Auto Scaling group are not looked up: the nodes belong to the platform and so do their alarms.

It fails with a clear message (exit 1) when something is absent: no application load balancer, or no target group
for a workload.

Usage:
    python scripts/discover_targets.py --repo-name NAME --namespace NAME [--github-env FILE]
        prints Name=value lines; --github-env appends CFN_PARAM_Name=value lines to that file
        (GITHUB_ENV), which scripts/cfn_deploy.py reads as parameter overrides
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from typing import Any

WORKLOADS = ("add", "sub", "mul", "div", "history")
REPO_TAG = "repo-name"
RESOURCE_TAG = "ingress.k8s.aws/resource"
API_INGRESS = "calculator-b-api"  # the authenticated Ingress (the other one only answers OPTIONS)
_NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
CALL_TIMEOUT_SECONDS = 120
DEFAULT_WAIT_SECONDS = 300
DEFAULT_POLL_SECONDS = 15


class DiscoveryError(Exception):
    """A dimension could not be found; the message says which one and where it was looked up."""


class NotYetThere(DiscoveryError):  # noqa: N818
    """The load balancer or a target group does not exist yet (the controller creates them after the Ingress)."""


def aws_json(args: list[str]) -> Any:
    command = ["aws", *args, "--output", "json"]
    try:
        completed = subprocess.run(  # noqa: S603
            command, capture_output=True, text=True, check=False, timeout=CALL_TIMEOUT_SECONDS
        )
    except subprocess.TimeoutExpired as error:
        raise DiscoveryError(f"aws {' '.join(args[:2])} timed out after {CALL_TIMEOUT_SECONDS} seconds") from error
    if completed.returncode != 0:
        raise DiscoveryError(f"aws {' '.join(args[:2])} failed: {completed.stderr.strip()[:500]}")
    return json.loads(completed.stdout) if completed.stdout.strip() else {}


def tag_map(mapping: dict[str, Any]) -> dict[str, str]:
    return {tag["Key"]: tag["Value"] for tag in mapping.get("Tags", [])}


def dimension(arn: str, kind: str) -> str:
    """'...:loadbalancer/app/k8s-x/abc' -> 'app/k8s-x/abc'; '...:targetgroup/k8s-x/abc' -> 'targetgroup/k8s-x/abc'."""
    _, _, resource = arn.partition(":" + kind + "/")
    if not resource:
        raise DiscoveryError(f"unexpected ARN for a {kind}: {arn.split(':')[-1]}")
    return resource if kind == "loadbalancer" else f"{kind}/{resource}"


def owns_workload(resource_tag: str, workload: str, namespace: str) -> bool:
    """The controller tag is `<namespace>/<ingress>-<service>:<port>`.

    Two Ingress objects share the load balancer and each one gets its own target group per service (the
    unauthenticated preflight one and the authenticated one). The alarm watches the authenticated one, which
    serves the real traffic; the service name must match exactly, not as a substring.
    """
    return resource_tag.rpartition(":")[0] == f"{namespace}/{API_INGRESS}-{workload}"


def find_load_balancer_and_target_groups(repo_name: str, namespace: str, resources: dict[str, Any]) -> dict[str, str]:
    balancers: list[str] = []
    target_groups: dict[str, list[str]] = {name: [] for name in WORKLOADS}
    for mapping in resources.get("ResourceTagMappingList", []):
        arn = mapping["ResourceARN"]
        if ":loadbalancer/app/" in arn:
            balancers.append(dimension(arn, "loadbalancer"))
        elif ":targetgroup/" in arn:
            resource_tag = tag_map(mapping).get(RESOURCE_TAG, "")
            for name in WORKLOADS:
                if owns_workload(resource_tag, name, namespace):
                    target_groups[name].append(dimension(arn, "targetgroup"))
    if not balancers:
        raise NotYetThere(
            f"no application load balancer with tag {REPO_TAG}={repo_name}: has Argo CD synced the application?"
        )
    if len(balancers) > 1:
        raise DiscoveryError(f"{len(balancers)} application load balancers carry tag {REPO_TAG}={repo_name}")
    found: dict[str, str] = {"LoadBalancerDimension": balancers[0]}
    for name in WORKLOADS:
        matches = sorted(set(target_groups[name]))
        if len(matches) != 1:
            raise (NotYetThere if not matches else DiscoveryError)(
                f"{len(matches)} target groups for the {name} service"
                f" (tag {RESOURCE_TAG} = {namespace}/{API_INGRESS}-{name}); expected one"
            )
        found[f"TargetGroup{name.capitalize()}"] = matches[0]
    return found


def discover(
    repo_name: str,
    namespace: str,
    *,
    wait_seconds: int = 0,
    poll_seconds: int = DEFAULT_POLL_SECONDS,
) -> dict[str, str]:
    """Find the dimensions; resources that do not exist yet are polled for up to wait_seconds, nothing else is."""
    polls = wait_seconds // max(poll_seconds, 1) + 1
    for attempt in range(polls):
        try:
            return _without_control_characters(_discover_once(repo_name, namespace))
        except NotYetThere as error:
            if attempt == polls - 1:
                if wait_seconds:
                    raise NotYetThere(f"{error} (after {wait_seconds} seconds of waiting)") from error
                raise
            time.sleep(poll_seconds)
    raise AssertionError("unreachable: the last attempt returns or raises")  # pragma: no cover


def _without_control_characters(values: dict[str, str]) -> dict[str, str]:
    """The values end up as lines of GITHUB_ENV: a line break in one of them would set another variable."""
    for name, value in values.items():
        if _CONTROL.search(value):
            raise DiscoveryError(f"the value of {name} has a control character")
    return values


def _discover_once(repo_name: str, namespace: str) -> dict[str, str]:
    for label, value in (("repository name", repo_name), ("namespace", namespace)):
        if not _NAME.fullmatch(value):
            raise DiscoveryError(f"the {label} is empty or has an unexpected format")
    resources = aws_json(
        [
            "resourcegroupstaggingapi",
            "get-resources",
            "--tag-filters",
            f"Key={REPO_TAG},Values={repo_name}",
            "--resource-type-filters",
            "elasticloadbalancing:loadbalancer",
            "elasticloadbalancing:targetgroup",
        ]
    )
    return find_load_balancer_and_target_groups(repo_name, namespace, resources)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo-name", required=True, help="value of the repo-name tag of the load balancer")
    parser.add_argument("--namespace", required=True, help="namespace of the application (platform contract value)")
    parser.add_argument(
        "--wait-seconds",
        type=int,
        default=DEFAULT_WAIT_SECONDS,
        help="how long to keep looking for a load balancer or target group that does not exist yet (0: look once)",
    )
    parser.add_argument("--github-env", metavar="FILE", help="append CFN_PARAM_<Name>=<value> lines to this file")
    args = parser.parse_args(argv)
    try:
        values = discover(args.repo_name, args.namespace, wait_seconds=max(args.wait_seconds, 0))
    except DiscoveryError as error:
        print(f"::error::{error}")
        return 1
    for name, value in values.items():
        print(f"{name}={value}")
    if args.github_env:
        with open(args.github_env, "a", encoding="utf-8") as handle:
            handle.writelines(f"CFN_PARAM_{name}={value}\n" for name, value in values.items())
    return 0


if __name__ == "__main__":
    sys.exit(main())
