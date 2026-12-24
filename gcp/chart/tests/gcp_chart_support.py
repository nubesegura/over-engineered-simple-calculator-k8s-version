"""Render the Google chart the way Argo CD does: build the dependency from the repository, then pass parameters."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from chart_support import CLIENT_ID, DIGEST, POOL_ID, find_helm

REPO = Path(__file__).resolve().parents[3]
PROJECT = "example-project"
REPOSITORY = f"us-central1-docker.pkg.dev/{PROJECT}/example/app"
HOST = "api-gke.example.invalid"
HTTP = ["add", "div", "history", "mul", "sub"]
Doc = dict[str, Any]
_BUILD = tempfile.TemporaryDirectory(prefix="gcp-chart-")  # removed when the tests end


def account(name: str, env: str) -> str:
    return f"sa-oecalc-gke-{name}-{env}@{PROJECT}.iam.gserviceaccount.com"


def parameters(env: str) -> dict[str, str]:
    """What the platform passes: the published values of the calculator, the release and the listener."""
    values = {
        "app.projectId": PROJECT,
        "app.dataStore": "firestore" if env == "dev" else "postgres",
        "app.allowedOrigin": "https://page.example.invalid",
        "auth.userPoolId": POOL_ID,
        "auth.appClientId": CLIENT_ID,
        "cursor.secretId": f"sm-oecalc-gke-cursor-{env}",
        "ingest.subscription": f"ps-uscentral1-oecalc-gke-ingest-{env}",
        "ingest.bucketName": f"bckt-uscentral1-oecalc-gke-ingest-example-{env}",
        "image.repository": REPOSITORY,
        "image.digest": DIGEST,
        "envType": env,
        "namespace.name": "calculator",
        "namespace.create": "false",
        **{f"serviceAccounts.{name}.email": account(name, env) for name in ("calc", "history", "ingest")},
    }
    if env == "dev":
        values["app.firestoreDatabase"] = "fs-uscentral1-oecalc-gke-history-dev"
    else:
        values["app.dbHost"] = "instance.example.us-central1.sql.goog"
        values["app.dbName"] = "calculator"
        values["serviceAccounts.migrate.email"] = account("migrate", env)
    return {f"calculator.{key}": value for key, value in values.items()} | {
        "gateway.name": "platform",
        "gateway.namespace": "platform-gateway",
        "gateway.sectionName": "https-calculator",
        "gateway.hostname": HOST,
    }


@cache
def built_chart() -> Path:
    """A copy of both charts at their paths in the repository, with the dependency built in the copy."""
    root = Path(_BUILD.name)
    skip = shutil.ignore_patterns("tests", "charts", "Chart.lock")
    for name in ("chart", "gcp/chart"):
        shutil.copytree(REPO / name, root / name, ignore=skip)
    result = _helm("dependency", "build", str(root / "gcp/chart"))
    assert result.returncode == 0, result.stderr
    return root / "gcp/chart"


def _helm(*args: str) -> subprocess.CompletedProcess[str]:
    helm = find_helm()
    assert helm is not None
    return subprocess.run([helm, *args], capture_output=True, text=True, encoding="utf-8", check=False)


def run_chart(
    command: str, env: str, overrides: Mapping[str, str] | None = None, drop: str = ""
) -> subprocess.CompletedProcess[str]:
    values = {**parameters(env), **(overrides or {})}
    values.pop(drop, None)
    args = ["-f", str(built_chart() / f"values-{env}.yaml"), "--namespace", "calculator"]
    for key, value in values.items():
        # Argo CD sends namespace.create without forceString
        args += ["--set" if value == "false" else "--set-string", f"{key}={value}"]
    release = ["calculator"] if command == "template" else []
    return _helm(command, *release, str(built_chart()), *args)


def render(env: str, overrides: Mapping[str, str] | None = None) -> list[Doc]:
    result = run_chart("template", env, overrides)
    assert result.returncode == 0, result.stderr
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def container_env(docs: list[Doc], name: str) -> dict[str, str]:
    """Variables of the only container of a Deployment or Job, by the argument it runs."""
    for doc in docs:
        if doc["kind"] in ("Deployment", "Job"):
            container = doc["spec"]["template"]["spec"]["containers"][0]
            if container["args"] == [name]:
                return {item["name"]: item["value"] for item in container["env"]}
    raise AssertionError(f"no pod runs {name}")
