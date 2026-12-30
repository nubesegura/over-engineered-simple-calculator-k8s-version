#!/usr/bin/env python3
"""Read-only check that nothing of the calculator is left in an environment after its destroy (spec 003, M4.5).

Only the resources of this repository are looked for; the platform (cluster, network, Argo CD, its keys and topic) and
the other applications have their own checks and are never listed here.

1. Resource Groups Tagging API: every resource tagged repo-name=<repository> and env-type=<env>. The load balancer
   and the target groups of the application (requirement 8.3) are created by the ingress class of the platform, which
   stamps repo-name but not env-type, so they are looked up apart by repo-name only. That is safe because this check
   is for the dev destroy only (main refuses other environments) and runs in the account of that environment, the
   same discriminator that backend_registry.py wait-gone uses. Entries that the index still lists but that no
   longer exist, or that are only tombstones (deleted load balancers, network interfaces), are reported apart and do
   not count.
2. Kinds the tagging API does not return or that carry no tags: IAM roles, secrets (also those scheduled for
   deletion), log groups, alarms and the SSM parameters of the application (the API backend registration, the chart
   values `/<context>/<env>/gitops-values/` and the values the stacks publish under `/<context>-eks/<env>/`), all by
   the naming convention of this project (<context> and eks in the name, -<env> suffix).
3. Known and expected residues are labelled, not hidden: KMS keys pending deletion and secrets scheduled for deletion.
4. Kept on purpose (data store DynamoDB), exactly three: the history stack, its table by name and the key behind its
   alias. They are never left over, but the run fails when the table exists and that key is not Enabled.
   With Terraform there is no history stack: the table and the key, under the same names.

A secret of a fixed name (app, cursor) that is scheduled for deletion keeps its name reserved, so it counts as left
over. With --secret-names only those two names are checked (before the first Terraform apply): exit 0 both free, 1 one
exists or stays scheduled for deletion after 10 minutes, 2 a read failed.

Usage: python post_destroy_check.py --repo-name <repository> --env dev [--profile P] [--region us-east-2]
       [--context oecalc] [--retries N] [--wait SECONDS] [--secret-names]
Exit code 0 only when nothing unexpected is left AND every check ran; 1 when something is left; 2 when a read fails;
3 (INCOMPLETE) when a check was skipped for a missing permission, because a skipped check is not proof that nothing is
left. Only list, describe and get calls are made, and every printed line passes scripts/redaction.py.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Any

from redaction import redact

Row = tuple[str, str]
RESIDUE_KMS_STATE = "PendingDeletion"
RESERVED_SECRETS = ("eks-app", "eks-cursor")  # created again with the same name by the next deployment
NAME_ATTEMPTS, NAME_WAIT_SECONDS = 20, 30  # deletion without recovery is asynchronous: up to 10 minutes


def aws(args: list[str], profile: str | None, region: str) -> dict[str, Any]:
    cmd = ["aws", *args, "--region", region, "--output", "json"] + (["--profile", profile] if profile else [])
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)  # noqa: S603
    if result.returncode != 0:
        redacted = redact(result.stderr.strip())[:200]
        raise RuntimeError(f"aws {' '.join(args[:2])} failed: {redacted}")
    data: dict[str, Any] = json.loads(result.stdout) if result.stdout.strip() else {}
    return data


def _not_found(exc: RuntimeError) -> bool:
    text = str(exc)
    return "NotFound" in text or "does not exist" in text or "MISSING" in text or "ResourceNotFound" in text


def _ec2_stale(rest: str, profile: str | None, region: str) -> bool:
    kind, _, rid = rest.partition("/")
    if kind == "natgateway":
        found = aws(["ec2", "describe-nat-gateways", "--nat-gateway-ids", rid], profile, region).get("NatGateways", [])
        return not found or found[0]["State"] == "deleted"
    if kind == "vpc-endpoint":
        found = aws(["ec2", "describe-vpc-endpoints", "--vpc-endpoint-ids", rid], profile, region).get(
            "VpcEndpoints", []
        )
        return not found or found[0]["State"] in ("deleted", "deleting")
    if kind == "instance":
        reservations = aws(["ec2", "describe-instances", "--instance-ids", rid], profile, region).get("Reservations")
        instances = [i for r in reservations or [] for i in r.get("Instances", [])]
        return not instances or all(i.get("State", {}).get("Name") == "terminated" for i in instances)
    if kind == "volume":
        volumes = aws(["ec2", "describe-volumes", "--volume-ids", rid], profile, region).get("Volumes")
        return not volumes or all(v.get("State") == "deleted" for v in volumes)
    by_id = {
        "network-interface": ("describe-network-interfaces", "--network-interface-ids", "NetworkInterfaces"),
        "launch-template": ("describe-launch-templates", "--launch-template-ids", "LaunchTemplates"),
        "network-acl": ("describe-network-acls", "--network-acl-ids", "NetworkAcls"),
        "snapshot": ("describe-snapshots", "--snapshot-ids", "Snapshots"),
        "key-pair": ("describe-key-pairs", "--key-pair-ids", "KeyPairs"),
        "dhcp-options": ("describe-dhcp-options", "--dhcp-options-ids", "DhcpOptions"),
        "flow-log": ("describe-flow-logs", "--flow-log-ids", "FlowLogs"),
        "security-group": ("describe-security-groups", "--group-ids", "SecurityGroups"),
        "subnet": ("describe-subnets", "--subnet-ids", "Subnets"),
        "vpc": ("describe-vpcs", "--vpc-ids", "Vpcs"),
        "route-table": ("describe-route-tables", "--route-table-ids", "RouteTables"),
        "internet-gateway": ("describe-internet-gateways", "--internet-gateway-ids", "InternetGateways"),
        "elastic-ip": ("describe-addresses", "--allocation-ids", "Addresses"),
    }
    if kind in by_id:
        command, flag, key = by_id[kind]
        return not aws(["ec2", command, flag, rid], profile, region).get(key)
    if kind == "security-group-rule":
        rules = aws(["ec2", "describe-security-group-rules", "--security-group-rule-ids", rid], profile, region).get(
            "SecurityGroupRules"
        )
        return not rules
    return False


# RDS ARN kind -> (describe command, identifier flag, key of the answer). A describe call that answers NotFound
# (DBInstanceNotFound, DBProxyNotFoundFault, ...) is handled by is_stale as "gone".
RDS_KINDS = {
    "db": ("describe-db-instances", "--db-instance-identifier", "DBInstances"),
    "cluster": ("describe-db-clusters", "--db-cluster-identifier", "DBClusters"),
    "subgrp": ("describe-db-subnet-groups", "--db-subnet-group-name", "DBSubnetGroups"),
    "pg": ("describe-db-parameter-groups", "--db-parameter-group-name", "DBParameterGroups"),
    "cluster-pg": (
        "describe-db-cluster-parameter-groups",
        "--db-cluster-parameter-group-name",
        "DBClusterParameterGroups",
    ),
    "og": ("describe-option-groups", "--option-group-name", "OptionGroupsList"),
    "db-proxy": ("describe-db-proxies", "--db-proxy-name", "DBProxies"),
    "snapshot": ("describe-db-snapshots", "--db-snapshot-identifier", "DBSnapshots"),
    "cluster-snapshot": ("describe-db-cluster-snapshots", "--db-cluster-snapshot-identifier", "DBClusterSnapshots"),
}


def _rds_stale(arn: str, rest: str, profile: str | None, region: str) -> bool:
    kind, _, name = rest.partition(":")
    if kind == "target-group":
        # The ARN does not name its proxy: it is gone when no existing proxy lists it.
        for proxy in aws(["rds", "describe-db-proxies"], profile, region).get("DBProxies", []):
            groups = aws(
                ["rds", "describe-db-proxy-target-groups", "--db-proxy-name", proxy["DBProxyName"]], profile, region
            ).get("TargetGroups", [])
            if any(g.get("TargetGroupArn") == arn for g in groups):
                return False
        return True
    if kind in RDS_KINDS:
        command, flag, key = RDS_KINDS[kind]
        return not aws(["rds", command, flag, name], profile, region).get(key)
    return False


def _elb_stale(arn: str, rest: str, profile: str | None, region: str) -> bool:
    if rest.startswith("loadbalancer/"):
        found = aws(["elbv2", "describe-load-balancers", "--load-balancer-arns", arn], profile, region)
        return not found.get("LoadBalancers")
    if rest.startswith("targetgroup/"):
        found = aws(["elbv2", "describe-target-groups", "--target-group-arns", arn], profile, region)
        return not found.get("TargetGroups")
    return False


def is_stale(arn: str, profile: str | None, region: str) -> bool:
    """True when the tagging index still lists a resource that no longer exists or is only a tombstone.

    The tagging API lags behind deletes; NAT gateways stay 'deleted' for about an hour and EKS clusters
    stay visible while deleting. Unknown types are never stale.
    """
    parts = arn.split(":", 5)
    service, rest = parts[2], parts[5]
    try:
        if service == "ec2":
            return _ec2_stale(rest, profile, region)
        if service == "rds":
            return _rds_stale(arn, rest, profile, region)
        if service == "elasticloadbalancing":
            return _elb_stale(arn, rest, profile, region)
    except RuntimeError as exc:
        return _not_found(exc)
    return False


def kept_history(a: argparse.Namespace, listed: set[str]) -> tuple[set[str], list[Row]]:
    """ARNs of the three kept items among the listed ones, and what is wrong with them. Nothing is called when
    neither the history stack nor its table is listed."""
    base = f"{a.region.replace('-', '')}-{a.context}-eks-history-{a.env}"
    stack = f":stack/stk-{base}/"
    table = f":table/tb-{base}"
    kept = {arn for arn in listed if (":cloudformation:" in arn and stack in arn) or arn.endswith(table)}
    if not kept:
        return kept, []
    try:
        key = aws(["kms", "describe-key", "--key-id", f"alias/kms-{base}"], a.profile, a.region)["KeyMetadata"]
    except RuntimeError as exc:
        if not _not_found(exc):
            raise
        key = {"Arn": "", "KeyState": "missing"}
    if key["KeyState"] == "Enabled":
        return kept | {key["Arn"]}, []
    broken = any(arn.endswith(table) for arn in kept)
    return kept, [("history key", f"alias/kms-{base} is {key['KeyState']}")] if broken else []


def short(arn: str) -> str:
    parts = arn.split(":", 5)
    return f"{parts[2]}:{parts[5]}" if len(parts) > 5 else arn


def is_project_name(name: str, context: str, suffix: str) -> bool:
    """Naming convention of this project: <context> and 'eks' in the name and the -<env> suffix."""
    return context in name and "eks" in name and (name.endswith(suffix) or f"{suffix}/" in name)


def reserved_secret_names(a: argparse.Namespace) -> list[str]:
    region_code = a.region.replace("-", "")
    return [f"sm-{region_code}-{a.context}-{descriptor}-{a.env}" for descriptor in RESERVED_SECRETS]


def check_secret_names(a: argparse.Namespace) -> int:
    """Before the first Terraform apply: both names free. Nothing is restored, deleted or imported."""
    for name in reserved_secret_names(a):
        for attempt in range(1, NAME_ATTEMPTS + 1):
            try:
                found = aws(["secretsmanager", "describe-secret", "--secret-id", name], a.profile, a.region)
            except RuntimeError as exc:
                if "ResourceNotFoundException" in str(exc):
                    show(f"Secret name free: {name}")
                    break
                show(f"cannot complete the check: {exc}")
                return 2
            deleted = found.get("DeletedDate")
            if not deleted:
                show(f"::error::The secret {name} already exists with no owner: it is a leftover")
                return 1
            if attempt == NAME_ATTEMPTS:
                show(f"::error::The name {name} is still reserved by a secret scheduled for deletion ({deleted})")
                return 1
            time.sleep(NAME_WAIT_SECONDS)
    return 0


def collect(a: argparse.Namespace) -> tuple[list[Row], list[Row], list[Row], list[str], list[Row]]:
    suffix = f"-{a.env}"
    left: list[Row] = []  # unexpected
    expected: list[Row] = []  # known residues
    stale: list[Row] = []  # listed by the tagging index but already gone or only tombstones
    skipped: list[str] = []  # checks that could not run (missing permission or empty input)

    tagged = aws(
        [
            "resourcegroupstaggingapi",
            "get-resources",
            "--tag-filters",
            f"Key=repo-name,Values={a.repo_name}",
            f"Key=env-type,Values={a.env}",
        ],
        a.profile,
        a.region,
    )
    balancers = aws(
        [
            "resourcegroupstaggingapi",
            "get-resources",
            "--tag-filters",
            f"Key=repo-name,Values={a.repo_name}",
            "--resource-type-filters",
            "elasticloadbalancing:loadbalancer",
            "elasticloadbalancing:targetgroup",
        ],
        a.profile,
        a.region,
    )
    listed = {item["ResourceARN"] for item in tagged.get("ResourceTagMappingList", [])}
    listed |= {item["ResourceARN"] for item in balancers.get("ResourceTagMappingList", [])}
    kept, problems = kept_history(a, listed)
    left.extend(problems)
    for arn in sorted(listed - kept):
        if ":kms:" in arn and ":key/" in arn:
            state = aws(["kms", "describe-key", "--key-id", arn], a.profile, a.region)["KeyMetadata"]["KeyState"]
            (expected if state == RESIDUE_KMS_STATE else left).append(("kms key", f"{short(arn)} ({state})"))
        elif is_stale(arn, a.profile, a.region):
            stale.append(("stale tag index entry", short(arn)))
        else:
            left.append(("tagged resource", short(arn)))

    def optional(name: str, fn: Callable[[], None]) -> None:
        try:
            fn()
        except RuntimeError as exc:
            if "AccessDenied" in str(exc) or "not authorized" in str(exc):
                skipped.append(name)
            else:
                raise

    def iam_roles() -> None:
        for r in aws(["iam", "list-roles"], a.profile, a.region).get("Roles", []):
            if not is_project_name(r["RoleName"], a.context, suffix):
                continue
            listed = aws(["iam", "list-role-tags", "--role-name", r["RoleName"]], a.profile, a.region)
            tags = {t["Key"]: t["Value"] for t in listed.get("Tags", [])}
            if tags.get("repo-name", a.repo_name) == a.repo_name:
                left.append(("iam role", r["RoleName"]))

    def secrets() -> None:
        listed = aws(["secretsmanager", "list-secrets", "--include-planned-deletion"], a.profile, a.region)
        for s in listed.get("SecretList", []):
            tags = {t["Key"]: t["Value"] for t in s.get("Tags", [])}
            if is_project_name(s["Name"], a.context, suffix) and tags.get("repo-name", a.repo_name) == a.repo_name:
                label = s["Name"] + (" (scheduled for deletion)" if s.get("DeletedDate") else "")
                pending = s.get("DeletedDate") and s["Name"] not in reserved_secret_names(a)
                (expected if pending else left).append(("secret", label))

    def log_groups() -> None:
        listed = aws(["logs", "describe-log-groups", "--log-group-name-pattern", a.context], a.profile, a.region)
        for g in listed.get("logGroups", []):
            name = g["logGroupName"]
            if not is_project_name(name, a.context, suffix):
                continue
            arn = g["arn"].removesuffix(":*")
            tags = aws(["logs", "list-tags-for-resource", "--resource-arn", arn], a.profile, a.region).get("tags", {})
            if tags.get("repo-name", a.repo_name) == a.repo_name:
                left.append(("log group", name))

    def parameters() -> None:
        for path in (
            f"/{a.context}/{a.env}/api-backends/eks",
            f"/{a.context}/{a.env}/gitops-values",
            f"/{a.context}-eks/{a.env}",
        ):
            listed = aws(["ssm", "get-parameters-by-path", "--path", path, "--recursive"], a.profile, a.region)
            left.extend(("ssm parameter", p["Name"]) for p in listed.get("Parameters", []))

    def alarms() -> None:
        for alarm in aws(["cloudwatch", "describe-alarms"], a.profile, a.region).get("MetricAlarms", []):
            if is_project_name(alarm["AlarmName"], a.context, suffix):
                left.append(("alarm", alarm["AlarmName"]))

    for name, fn in (
        ("iam roles", iam_roles),
        ("cloudwatch alarms", alarms),
        ("secrets", secrets),
        ("log groups", log_groups),
        ("ssm parameters", parameters),
    ):
        optional(name, fn)
    return left, expected, stale, skipped, [("history", short(arn)) for arn in sorted(kept)]


def show(line: str) -> None:
    """Print one line of the report through the redaction filter (names only, never an account id)."""
    print(redact(line))


def print_report(
    a: argparse.Namespace,
    left: list[Row],
    expected: list[Row],
    stale: list[Row],
    skipped: list[str],
    kept: list[Row],
) -> None:
    show(f"Post-destroy check: repo-name={a.repo_name} env={a.env} (read-only)")
    for title, rows in (
        ("LEFT OVER", left),
        ("Expected residues (not an error)", expected),
        *([("Kept on purpose", kept)] if kept else []),
        ("Tombstones already gone (not an error; the tag index keeps them for a while)", stale),
    ):
        show(f"\n{title}: {len(rows)}")
        counts: dict[str, int] = {}
        for category, _ in rows:
            counts[category] = counts.get(category, 0) + 1
        for category, n in sorted(counts.items()):
            show(f"  {category}: {n}")
        if rows is not stale:
            for category, item in rows[:60]:
                show(f"    - {category}: {item}")
    if skipped:
        show(f"\nSKIPPED (not verified): {', '.join(skipped)}")
        show("INCOMPLETE: a skipped check is not proof that nothing is left, so this run is not a clean result")
    print("\nNot covered: the SAM artifacts bucket of the add-ons baseline (kept on purpose) and the platform.")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo-name", required=True)
    ap.add_argument("--env", required=True)
    ap.add_argument("--profile")
    ap.add_argument("--region", default="us-east-2")
    ap.add_argument("--context", default="oecalc", help="project context segment of the naming convention")
    ap.add_argument("--retries", type=int, default=1, help="passes while something is left (deletes can lag)")
    ap.add_argument("--wait", type=int, default=60, help="seconds between passes")
    ap.add_argument("--secret-names", action="store_true", help="only check that the two secret names are free")
    a = ap.parse_args(argv)
    if a.env != "dev":
        print("cannot complete the check: it is for the dev destroy only (the load balancers are found by repo-name)")
        return 2
    if a.secret_names:
        return check_secret_names(a)
    try:
        for attempt in range(1, max(a.retries, 1) + 1):
            left, expected, stale, skipped, kept = collect(a)
            if not left or attempt == a.retries:
                break
            print(f"pass {attempt}: {len(left)} left, waiting {a.wait}s", flush=True)
            time.sleep(a.wait)
    except (RuntimeError, subprocess.TimeoutExpired, json.JSONDecodeError, KeyError) as exc:
        print(f"cannot complete the check: {exc}")
        return 2
    print_report(a, left, expected, stale, skipped, kept)
    if left:
        return 1
    return 3 if skipped else 0


if __name__ == "__main__":
    sys.exit(main())
