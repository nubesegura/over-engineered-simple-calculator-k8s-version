"""The Google chart as Argo CD renders it, for dev (Firestore) and prod (Cloud SQL)."""

from __future__ import annotations

import ast
from typing import Any

import pytest
import yaml
from chart_support import CLIENT_ID, DIGEST, HELM_MISSING, POOL_ID, find_helm, named, of_kind, pod_specs
from gcp_chart_support import HOST, HTTP, REPO, REPOSITORY, Doc, account, container_env, parameters, render, run_chart

pytestmark = pytest.mark.skipif(find_helm() is None, reason=HELM_MISSING)

# The kinds that the platform lets the application create
PLATFORM_KINDS = {
    "Deployment",
    "HorizontalPodAutoscaler",
    "Job",
    "NetworkPolicy",
    "PodDisruptionBudget",
    "Service",
    "ServiceAccount",
    "HTTPRoute",
    "HealthCheckPolicy",
}
COMMON = {"CLOUD_PROVIDER", "GCP_PROJECT_ID", "ENVIRONMENT", "LOG_LEVEL", "DATA_STORE"}
STORE = {
    "dev": {"FIRESTORE_DATABASE"},
    "prod": {"DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "SSL_ROOT_CERT"},
}
WEB = {"ALLOWED_ORIGIN", "COGNITO_ISSUER", "COGNITO_CLIENT_ID"}
HOOK = "argocd.argoproj.io/hook"
WAVE = "argocd.argoproj.io/sync-wave"
IDENTITY = "iam.gke.io/gcp-service-account"


@pytest.fixture(scope="module", params=["dev", "prod"])
def env(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture(scope="module")
def docs(env: str) -> list[Doc]:
    return render(env)


def test_lint_passes(env: str) -> None:
    result = run_chart("lint", env)
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_dependency_is_the_shared_chart_of_this_commit() -> None:
    dependency = yaml.safe_load((REPO / "gcp/chart/Chart.yaml").read_text("utf-8"))["dependencies"]
    shared = yaml.safe_load((REPO / "chart/Chart.yaml").read_text("utf-8"))
    assert dependency == [{"name": "calculator", "version": shared["version"], "repository": "file://../../chart"}]
    # Argo CD builds only the first level: a dependency of the shared chart would be left out without an error
    assert "dependencies" not in shared


def test_only_the_kinds_of_the_platform_in_the_namespace(env: str, docs: list[Doc]) -> None:
    kinds = {doc["kind"] for doc in docs}
    assert kinds == (PLATFORM_KINDS if env == "prod" else PLATFORM_KINDS - {"Job", "PodDisruptionBudget"})
    assert {doc["metadata"]["namespace"] for doc in docs} == {"calculator"}


def test_nothing_of_aws_except_the_cognito_issuer(docs: list[Doc]) -> None:
    text = yaml.safe_dump(docs).lower().replace("https://cognito-idp.us-east-2.amazonaws.com/", "")
    for word in ("aws", "arn:", "alb.", "eks", "169.254.170.23"):
        assert word not in text, word


def test_the_route_has_the_exact_host_listener_and_paths(docs: list[Doc]) -> None:
    routes = of_kind(docs, "HTTPRoute")
    assert len(routes) == 1
    spec = routes[0]["spec"]
    assert spec["hostnames"] == [HOST]
    assert spec["parentRefs"] == [
        {
            "group": "gateway.networking.k8s.io",
            "kind": "Gateway",
            "name": "platform",
            "namespace": "platform-gateway",
            "sectionName": "https-calculator",
        }
    ]
    found: dict[str, list[dict[str, str]]] = {}
    for rule in spec["rules"]:
        assert set(rule) == {"matches", "backendRefs"}
        [backend] = rule["backendRefs"]
        assert backend == {"group": "", "kind": "Service", "name": backend["name"], "port": 8443, "weight": 1}
        found[backend["name"]] = [match["path"] for match in rule["matches"]]
    assert found == {
        name: [{"type": "Exact", "value": f"/api/{prefix}v1/{name}"} for prefix in ("", "gke/")] for name in HTTP
    }


def test_every_service_has_its_https_health_check(docs: list[Doc]) -> None:
    services = of_kind(docs, "Service")
    assert sorted(doc["metadata"]["name"] for doc in services) == HTTP
    assert all(doc["spec"]["ports"][0]["appProtocol"] == "HTTPS" for doc in services)
    policies = of_kind(docs, "HealthCheckPolicy")
    assert sorted(doc["spec"]["targetRef"]["name"] for doc in policies) == HTTP
    for policy in policies:
        assert policy["spec"]["targetRef"]["kind"] == "Service"
        default = policy["spec"]["default"]
        assert default["timeoutSec"] <= default["checkIntervalSec"]
        assert default["config"] == {
            "type": "HTTPS",
            "httpsHealthCheck": {"portSpecification": "USE_FIXED_PORT", "port": 8443, "requestPath": "/health"},
        }


def test_every_pod_asks_for_arm_nodes_with_both_labels(docs: list[Doc]) -> None:
    for name, spec in pod_specs(docs):
        assert spec["nodeSelector"] == {
            "cloud.google.com/compute-class": "autopilot-arm",
            "kubernetes.io/arch": "arm64",
        }, name


def test_every_pod_meets_the_restricted_level_and_has_limits(docs: list[Doc]) -> None:
    for name, spec in pod_specs(docs):
        assert spec["securityContext"]["runAsNonRoot"] is True, name
        assert spec["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}, name
        assert spec["automountServiceAccountToken"] is False, name
        [container] = spec["containers"]
        context = container["securityContext"]
        assert context["allowPrivilegeEscalation"] is False and context["readOnlyRootFilesystem"] is True, name
        assert context["capabilities"] == {"drop": ["ALL"]}, name
        assert container["image"] == f"{REPOSITORY}@{DIGEST}", name
        for section in ("requests", "limits"):
            assert set(container["resources"][section]) == {"cpu", "memory"}, name


def test_replicas(env: str, docs: list[Doc]) -> None:
    minimum = {doc["spec"]["minReplicas"] for doc in of_kind(docs, "HorizontalPodAutoscaler")}
    assert minimum == ({2} if env == "prod" else {1})
    assert len(of_kind(docs, "PodDisruptionBudget")) == (5 if env == "prod" else 0)


def test_http_pods_wait_before_they_stop_and_the_worker_does_not(docs: list[Doc]) -> None:
    for name, spec in pod_specs(docs):
        [container] = spec["containers"]
        if name in HTTP:
            wait = container["lifecycle"]["preStop"]["sleep"]["seconds"]
            assert wait == 120
            assert spec["terminationGracePeriodSeconds"] - wait > 60, "a request may last 60 seconds"
        else:
            assert "lifecycle" not in container, name
        if name == "ingest":
            assert spec["terminationGracePeriodSeconds"] == 30


def test_each_account_is_linked_to_its_google_account(env: str, docs: list[Doc]) -> None:
    names = ["calc", "history", "ingest"] + (["migrate"] if env == "prod" else [])
    linked = {
        doc["metadata"]["name"]: doc["metadata"]["annotations"][IDENTITY] for doc in of_kind(docs, "ServiceAccount")
    }
    assert linked == {name: account(name, env) for name in names}


def test_variables_of_each_pod(env: str, docs: list[Doc]) -> None:
    base = COMMON | STORE[env]
    for name in HTTP:
        extra = {"CURSOR_KEY_SECRET_ID"} if name == "history" else set()
        assert set(container_env(docs, name)) == base | WEB | extra, name
    assert set(container_env(docs, "ingest")) == base | {"INGEST_SUBSCRIPTION", "INGEST_BUCKET"}
    values = container_env(docs, "history")
    assert values["CLOUD_PROVIDER"] == "gcp" and values["ENVIRONMENT"] == env
    assert values["COGNITO_ISSUER"] == f"https://cognito-idp.us-east-2.amazonaws.com/{POOL_ID}"
    assert values["COGNITO_CLIENT_ID"] == CLIENT_ID


def test_the_migration_runs_before_the_pods_in_prod() -> None:
    docs = render("prod")
    [job] = of_kind(docs, "Job")
    hooks = [job, named(docs, "ServiceAccount", "migrate"), named(docs, "NetworkPolicy", "migrate-network")]
    assert [doc["metadata"]["annotations"][HOOK] for doc in hooks] == ["PreSync"] * 3
    waves = [int(doc["metadata"]["annotations"][WAVE]) for doc in hooks]
    assert waves[1] < waves[2] < waves[0]
    users = {"DB_USER_CALC", "DB_USER_HISTORY", "DB_USER_INGEST"}
    values = container_env(docs, "migrate")
    assert set(values) == COMMON | STORE["prod"] | users
    # The sign-in name of an account in Cloud SQL has no ".gserviceaccount.com"
    assert values["DB_USER"] == account("migrate", "prod").removesuffix(".gserviceaccount.com")
    assert values["DB_USER_CALC"] == container_env(docs, "add")["DB_USER"]
    assert values["DB_USER_HISTORY"] == container_env(docs, "history")["DB_USER"]
    assert values["DB_USER_INGEST"] == container_env(docs, "ingest")["DB_USER"]


def test_dev_has_no_migration() -> None:
    docs = render("dev")
    assert not of_kind(docs, "Job")
    assert "migrate" not in {doc["metadata"]["name"] for doc in of_kind(docs, "ServiceAccount")}


def test_a_missing_deployment_value_stops_the_render(env: str) -> None:
    # These have a value in the files of the charts
    optional = {f"calculator.{key}" for key in ("envType", "namespace.name", "namespace.create", "app.dbName")}
    for key in parameters(env).keys() - optional:
        assert run_chart("template", env, drop=key).returncode != 0, key


@pytest.mark.parametrize("store", ["dynamodb", "other"])
def test_a_store_of_another_cloud_is_refused(store: str) -> None:
    result = run_chart("template", "dev", {"calculator.app.dataStore": store})
    assert result.returncode != 0 and "must be firestore or postgres" in result.stderr


def test_values_files_hold_only_known_keys_and_no_deployment_value() -> None:
    def load(name: str) -> dict[str, Any]:
        data: dict[str, Any] = yaml.safe_load((REPO / name).read_text("utf-8"))
        return data

    shared = load("chart/values.yaml")
    for name in ("values.yaml", "values-dev.yaml", "values-prod.yaml"):
        assert load(f"gcp/chart/{name}")["calculator"].keys() <= shared.keys(), name
    assert not any(load("gcp/chart/values.yaml")["gateway"].values())


def _worker_shutdown_wait_seconds() -> float:
    """Read from the source: importing the worker's package would need its libraries."""
    path = REPO / "src/backend/calculator_core/src/calculator_core/adapters/inbound/pubsub_worker.py"
    [value] = [
        ast.literal_eval(node.value)
        for node in ast.parse(path.read_text("utf-8")).body
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "SHUTDOWN_WAIT_SECONDS"
    ]
    return float(value)


def test_the_worker_stops_within_the_grace_period_of_its_pod(docs: list[Doc]) -> None:
    grace = named(docs, "Deployment", "ingest")["spec"]["template"]["spec"]["terminationGracePeriodSeconds"]

    assert grace == 30
    assert _worker_shutdown_wait_seconds() < grace
