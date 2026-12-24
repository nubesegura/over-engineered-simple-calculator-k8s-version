"""Network rules of the Google chart. The platform opens name resolution and the metadata server by itself."""

from __future__ import annotations

import pytest
from chart_support import HELM_MISSING, find_helm, named, of_kind
from gcp_chart_support import HTTP, Doc, render

pytestmark = pytest.mark.skipif(find_helm() is None, reason=HELM_MISSING)

LOAD_BALANCER = ["35.191.0.0/16", "130.211.0.0/22"]
PRIVATE = ["10.0.0.0/8", "100.64.0.0/10", "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16"]
HTTPS = {
    "to": [{"ipBlock": {"cidr": "0.0.0.0/0", "except": PRIVATE}}],
    "ports": [{"protocol": "TCP", "port": 443}],
}
DATABASE = {"to": [{"ipBlock": {"cidr": "10.71.16.0/20"}}], "ports": [{"protocol": "TCP", "port": 5432}]}


@pytest.fixture(scope="module", params=["dev", "prod"])
def env(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture(scope="module")
def docs(env: str) -> list[Doc]:
    return render(env)


def test_one_policy_per_workload_and_the_default_deny(env: str, docs: list[Doc]) -> None:
    workloads = [*HTTP, "ingest"] + (["migrate"] if env == "prod" else [])
    names = {doc["metadata"]["name"] for doc in of_kind(docs, "NetworkPolicy")}
    assert names == {"default-deny-all", *(f"{name}-network" for name in workloads)}
    deny = named(docs, "NetworkPolicy", "default-deny-all")["spec"]
    assert deny == {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}


def test_only_the_load_balancer_enters_and_only_to_the_http_pods(docs: list[Doc]) -> None:
    for policy in of_kind(docs, "NetworkPolicy"):
        if policy["metadata"]["name"].removesuffix("-network") in HTTP:
            assert policy["spec"]["ingress"] == [
                {
                    "from": [{"ipBlock": {"cidr": cidr}} for cidr in LOAD_BALANCER],
                    "ports": [{"protocol": "TCP", "port": 8443}],
                }
            ]
        else:
            assert "ingress" not in policy["spec"]
            assert "Ingress" in policy["spec"]["policyTypes"]


def test_exits_are_https_and_the_database_only_in_prod(env: str, docs: list[Doc]) -> None:
    for policy in of_kind(docs, "NetworkPolicy"):
        name = policy["metadata"]["name"]
        if name == "migrate-network":
            assert policy["spec"]["egress"] == [DATABASE]
        elif name != "default-deny-all":
            assert policy["spec"]["egress"] == ([DATABASE, HTTPS] if env == "prod" else [HTTPS]), name
