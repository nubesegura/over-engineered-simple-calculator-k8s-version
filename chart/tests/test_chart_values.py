"""Checks of the chart files that need no helm: values, environment files and template text."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from chart_support import CHART, HELM_MISSING

ROUTES = {
    "add": ["/api/v1/add", "/api/eks/v1/add"],
    "sub": ["/api/v1/sub", "/api/eks/v1/sub"],
    "mul": ["/api/v1/mul", "/api/eks/v1/mul"],
    "div": ["/api/v1/div", "/api/eks/v1/div"],
    "history": ["/api/v1/history", "/api/eks/v1/history"],
}
TEMPLATES = sorted((CHART / "templates").glob("*"))
ALLOWED_KINDS = {
    "Namespace",
    "ServiceAccount",
    "Deployment",
    "Service",
    "PodDisruptionBudget",
    "HorizontalPodAutoscaler",
    "Job",
    "NetworkPolicy",
    "Ingress",
}


def load(name: str) -> dict[str, Any]:
    data = yaml.safe_load((CHART / name).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def flatten(data: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for key, value in data.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict) and value:
            flat.update(flatten(value, f"{path}."))
        else:
            flat[path] = value
    return flat


def test_helm_missing_message_is_clear() -> None:
    """The render tests skip with this text when helm is not installed; the checks in this file still run."""
    assert "helm" in HELM_MISSING and "skipped" in HELM_MISSING


def test_workloads_map_to_the_contract_routes() -> None:
    values = load("values.yaml")
    http = {name: w for name, w in values["workloads"].items() if w["kind"] == "http"}
    assert set(http) == set(ROUTES)
    for name, workload in http.items():
        assert workload["routes"] == ROUTES[name]
    assert {name for name, w in values["workloads"].items() if w["kind"] == "worker"} == {"ingest"}
    assert "routes" not in values["workloads"]["ingest"] and values["workloads"]["ingest"]["replicas"] == 1
    accounts = {name: workload["serviceAccount"] for name, workload in values["workloads"].items()}
    assert accounts == {
        "add": "calc",
        "sub": "calc",
        "mul": "calc",
        "div": "calc",
        "history": "history",
        "ingest": "ingest",
    }
    assert values["serviceAccounts"] == ["calc", "history", "migrate", "ingest"]
    assert values["migrate"]["serviceAccount"] == "migrate"


def test_image_values_have_no_tag() -> None:
    image = load("values.yaml")["image"]
    assert set(image) == {"repository", "digest", "pullPolicy"}
    assert image["digest"] == "" and image["repository"] == ""


def test_every_profile_has_requests_and_limits() -> None:
    profiles = load("values.yaml")["resourceProfiles"]
    for name, profile in profiles.items():
        for section in ("requests", "limits"):
            assert profile[section]["cpu"] and profile[section]["memory"], f"{name}.{section}"
    assert profiles["calc"]["requests"]["cpu"] == "100m"


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_environment_files_only_hold_environment_values(env: str) -> None:
    allowed = {
        "envType",
        "replicaCount",
        "app.allowedOrigin",
        "app.logLevel",
        "network.vpcCidr",
        "network.albCidrs",
        "network.databaseCidrs",
        "ingress.wafAclArn",
        "ingress.wafRequired",
    }
    base = flatten(load("values.yaml"))
    for key in flatten(load(f"values-{env}.yaml")):
        assert key in allowed, key
        assert key in base, f"{key} is not a key of values.yaml"


def test_environments_set_the_expected_differences() -> None:
    dev, prod = load("values-dev.yaml"), load("values-prod.yaml")
    assert dev["envType"] == "dev" and prod["envType"] == "prod"
    assert dev["replicaCount"] == 1 and prod["replicaCount"] == 2
    assert dev["ingress"]["wafAclArn"] == "" and "wafRequired" not in dev["ingress"]
    assert prod["ingress"]["wafRequired"] is True


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_environment_subnet_cidrs_lie_inside_the_vpc_range(env: str) -> None:
    # The VPC belongs to the platform (VpcCidr is no longer a parameter of this repository), so the chart can only
    # promise that its own CIDR values are consistent with each other.
    import ipaddress

    network = load(f"values-{env}.yaml")["network"]
    vpc = ipaddress.IPv4Network(network["vpcCidr"])
    subnets = [ipaddress.IPv4Network(cidr) for cidr in network["albCidrs"] + network["databaseCidrs"]]
    assert len(subnets) == 4
    assert all(subnet.subnet_of(vpc) for subnet in subnets)
    assert len(set(subnets)) == len(subnets)
    assert not any(a.overlaps(b) for i, a in enumerate(subnets) for b in subnets[i + 1 :])


def test_chart_files_have_no_account_ids_or_secrets() -> None:
    files = [p for p in CHART.rglob("*") if p.is_file() and "tests" not in p.relative_to(CHART).parts]
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"(?<![0-9])[0-9]{12}(?![0-9])", text), f"account-like number in {path.name}"
        assert not re.search(r"AKIA[0-9A-Z]{16}", text), path.name
        assert "BEGIN PRIVATE KEY" not in text, path.name


def test_template_kinds_are_the_expected_ones() -> None:
    kinds: set[str] = set()
    for path in TEMPLATES:
        kinds.update(re.findall(r"^kind: (\w+)", path.read_text(encoding="utf-8"), flags=re.MULTILINE))
    assert kinds == ALLOWED_KINDS


@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: Path(p).name)
def test_templates_have_no_dangerous_settings(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    for forbidden in ("kind: Secret", "hostPath", "hostNetwork", "hostPID", "hostIPC", "privileged: true"):
        assert forbidden not in text
    assert ":latest" not in text
    assert "secretKeyRef" not in text


def test_files_are_utf8_with_lf() -> None:
    for path in CHART.rglob("*"):
        if path.is_file() and (path.suffix in {".yaml", ".tpl", ".py", ".md"} or path.name == ".helmignore"):
            data = path.read_bytes()
            assert b"\r" not in data, path
            data.decode("utf-8")


def test_namespace_keeps_the_helm_ownership_metadata() -> None:
    """The namespace is applied with kubectl before `helm install` in the CodeBuild path: without the Helm ownership
    annotations the release refuses to adopt it."""
    text = (CHART / "templates" / "namespace.yaml").read_text(encoding="utf-8")
    assert "meta.helm.sh/release-name: {{ " in text
    assert "meta.helm.sh/release-namespace: {{ " in text


@pytest.mark.parametrize("template", ["migrate-serviceaccount.yaml", "migrate-networkpolicy.yaml", "migrate-job.yaml"])
def test_migration_templates_are_argocd_presync_hooks_without_helm_ownership(template: str) -> None:
    text = (CHART / "templates" / template).read_text(encoding="utf-8")
    assert "argocd.argoproj.io/hook: PreSync" in text, template
    assert "argocd.argoproj.io/hook-delete-policy: BeforeHookCreation" in text, template
    assert "meta.helm.sh/" not in text, template


def test_migrate_values_have_the_job_deadline_and_no_ttl() -> None:
    migrate = load("values.yaml")["migrate"]
    assert migrate["activeDeadlineSeconds"] == 100 and "ttlSecondsAfterFinished" not in migrate


def test_ingress_values_hold_the_class_and_no_group_or_security_group_value() -> None:
    ingress = load("values.yaml")["ingress"]
    assert ingress["className"] == "alb-calculator"
    assert not {"groupName", "preflightOrder", "authOrder"} & ingress.keys()
    # the platform security groups are supplied by the pipeline: nothing is stored in the repository
    assert ingress["securityGroupId"] == "" and ingress["backendSecurityGroupId"] == ""


# Annotations that the platform ingress guard refuses (the IngressClass carries scheme, ssl policy, tags and the
# load balancer attributes) and the ones that still conflict with the guard (kept until the platform decides).
CLASS_OWNED = ("scheme", "ssl-policy", "load-balancer-attributes", "tags")
STILL_CONFLICTING = ("jwt-validation", "conditions.")


def ingress_template_text() -> str:
    return "".join(
        (CHART / "templates" / name).read_text(encoding="utf-8") for name in ("ingress.yaml", "_helpers.tpl")
    )


@pytest.mark.parametrize("key", CLASS_OWNED)
def test_templates_do_not_set_the_annotations_the_ingress_class_owns(key: str) -> None:
    assert f"alb.ingress.kubernetes.io/{key}:" not in ingress_template_text()


def test_alb_annotations_are_in_the_guard_allowlist_except_the_known_conflicts() -> None:
    allowed = {
        "listen-ports",
        "ssl-redirect",
        "certificate-arn",
        "target-type",
        "backend-protocol",
        "load-balancer-name",
        "manage-backend-security-group-rules",
        "security-groups",
        "wafv2-acl-arn",
    }
    used = set(re.findall(r"alb\.ingress\.kubernetes\.io/([a-z0-9.-]+)", ingress_template_text()))
    refused = {key for key in used if key not in allowed and not key.startswith("healthcheck-")}
    assert {key.rstrip(".") for key in refused} == {key.rstrip(".") for key in STILL_CONFLICTING}


def test_ingress_values_hold_no_value_for_what_the_class_owns() -> None:
    values = load("values.yaml")
    assert not {"sslPolicy", "accessLogs"} & values["ingress"].keys()
    assert "tags" not in values["ingress"]


def test_ingress_names_sort_the_preflight_before_the_authenticated_object() -> None:
    """Without group.order the controller sorts rules by namespace/name: OPTIONS must be matched before the JWT rule."""
    text = (CHART / "templates" / "ingress.yaml").read_text(encoding="utf-8")
    names = re.findall(r"^  name: (\S+)$", text, flags=re.MULTILINE)
    assert names == ["calculator-a-preflight", "calculator-b-api"]
    assert sorted(names) == names


def test_the_chart_holds_no_quota_and_no_limit_range_because_the_platform_registration_owns_them() -> None:
    assert not (CHART / "templates" / "quota.yaml").exists()
    values = load("values.yaml")
    assert "quota" not in values and "limitRange" not in values
    assert "quota" not in load("values-prod.yaml") and "quota" not in load("values-dev.yaml")
    for template in TEMPLATES:
        if template.is_file():
            assert "kind: ResourceQuota" not in template.read_text("utf-8")
            assert "kind: LimitRange" not in template.read_text("utf-8")
