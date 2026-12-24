"""Checks before a run: every wrong case stops, and the published values are the ones that the chart expects."""

from __future__ import annotations

import io
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import preflight
import pytest
from gcp_chart_support import parameters

REPO = Path(__file__).resolve().parents[3]
UNITS = REPO / "gcp/terraform/components"
DIGEST = "sha256:" + "a" * 64
IMAGE = f"us-central1-docker.pkg.dev/example-project/example/calculator@{DIGEST}"
NUMBER = "123456789012"
# Given by Argo CD with each release or by the registration, never by the unit "values"
NOT_PUBLISHED = {"image.digest", "envType", "namespace.name", "namespace.create"}


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    documents: dict[str, Any] = {
        "baseline/contract.json": {"contractVersion": "1.2.0", "envType": "dev"},
        "platform/contract.json": {"contractVersion": "1.0.0", "envType": "dev"},
        "platform/apps/calculator.json": {"context": "oecalc"},
        preflight.VALUES: {
            "app.dataStore": "firestore",
            "image.repository": "us-central1-docker.pkg.dev/example-project/example/calculator",
            "ingest.bucketName": "example-files",
        },
    }

    def gcloud(*args: str) -> str:
        name = args[-1].removeprefix("gs://contracts/")
        if name not in documents:
            raise preflight.PreflightError("gcloud storage cat failed")
        value = documents[name]
        return value if isinstance(value, str) else json.dumps(value)

    monkeypatch.setattr(preflight, "gcloud", gcloud)
    return documents


def environment(root: Path, env: str, store: str, *units: str) -> Path:
    for unit in units:
        (root / env / unit).mkdir(parents=True)
    (root / env / "env.hcl").write_text(f'locals {{\n  data_store = "{store}"\n}}\n', encoding="utf-8")
    return root


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_both_environments_use_their_store(env: str) -> None:
    assert preflight.main(["config", "--env", env]) == 0


@pytest.mark.parametrize(
    ("env", "store", "units"),
    [
        ("dev", "postgres", ["database"]),
        ("dev", "firestore", ["history", "database"]),
        ("dev", "firestore", ["registry"]),
        ("prod", "firestore", ["history"]),
    ],
)
def test_a_wrong_store_stops(tmp_path: Path, env: str, store: str, units: list[str]) -> None:
    with pytest.raises(preflight.PreflightError, match=f"{env} must"):
        preflight.check_config(env, environment(tmp_path, env, store, *units))


def test_the_contracts_of_the_environment_are_accepted(bucket: dict[str, Any]) -> None:
    assert preflight.main(["contract", "--env", "dev", "--bucket", "contracts"]) == 0


@pytest.mark.parametrize(
    ("name", "document"),
    [
        ("baseline/contract.json", {"contractVersion": "2.0.0", "envType": "dev"}),
        ("platform/contract.json", {"contractVersion": "10.0.0", "envType": "dev"}),
        ("platform/contract.json", {"contractVersion": "1.0.0", "envType": "prod"}),
        ("platform/contract.json", {}),
        ("platform/contract.json", "not json"),
        ("platform/contract.json", []),
        ("platform/contract.json", None),
        ("platform/apps/calculator.json", {"context": "other"}),
    ],
)
def test_a_wrong_contract_stops_and_is_named(
    bucket: dict[str, Any], capsys: pytest.CaptureFixture[str], name: str, document: Any
) -> None:
    if document is None:
        del bucket[name]
    else:
        bucket[name] = document
    assert preflight.main(["contract", "--env", "dev", "--bucket", "contracts"]) == 1
    assert name in capsys.readouterr().err


def test_the_published_values_become_step_outputs(
    bucket: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    command = ["published", "--env", "dev", "--bucket", "contracts"]
    assert preflight.main(command) == 0
    assert "ingest_bucket=example-files\n" in (tmp_path / "output").read_text(encoding="utf-8")
    assert "example-files" not in capsys.readouterr().out
    bucket[preflight.VALUES]["ingest.bucketName"] = "x\nother=1"
    assert preflight.main(command) == 1
    bucket[preflight.VALUES]["app.dataStore"] = "postgres"
    assert preflight.main(command) == 1


# ------------------------------------------------------------------ names agreed with the chart and the registration
def published_keys(env: str) -> set[str]:
    """Keys that the unit "values" writes, read from its code."""
    text = (UNITS / "values/main.tf").read_text(encoding="utf-8")
    store = {"dev": "if !local.postgres", "prod": "if local.postgres"}[env]
    lines = [line for line in text.splitlines() if "if " not in line or store in line]
    keys = set(re.findall(r'"((?:image|app|auth|cursor|ingest)\.\w+)"\s*=', "\n".join(lines)))
    accounts = ["calc", "history", "ingest", *(["migrate"] if env == "prod" else [])]
    return keys | {f"serviceAccounts.{name}.email" for name in accounts}


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_the_published_keys_are_the_ones_that_the_chart_expects(env: str) -> None:
    expected = {key.removeprefix("calculator.") for key in parameters(env) if key.startswith("calculator.")}
    assert published_keys(env) == expected - NOT_PUBLISHED


def real_values(env: str) -> dict[str, str]:
    """The names that the units build, from the expressions in their code."""
    known = {
        "var.region_code": "uscentral1",
        "var.region": "us-central1",
        "var.context": "oecalc",
        "var.part": "gke",
        "var.env_type": env,
        "var.project_id": "example-project",
        "local.name": "uscentral1-oecalc-gke-ingest",
    }

    def build(unit: str, pattern: str) -> str:
        found = re.search(pattern, (UNITS / unit / "main.tf").read_text(encoding="utf-8"))
        assert found, (unit, pattern)
        return re.sub(r"\$\{([^}]+)\}", lambda match: known[match[1]], found[1])

    values = {
        "image.repository": "us-central1-docker.pkg.dev/example-project/"
        + build("registry", r'repository = "([^"]+)"')
        + "/calculator",
        "cursor.secretId": f"sm-oecalc-{build('cursor', r'descriptor\s*=\s*"([^"]+)"')}-{env}",
        "ingest.subscription": build("storage", r'"google_pubsub_subscription" "ingest" \{\s*name\s*=\s*"([^"]+)"'),
        "ingest.bucketName": f"bckt-uscentral1-oecalc-{build('storage', r'descriptor\s*=\s*"([^"]+)"')}-{NUMBER}-{env}",
    }
    if env == "dev":
        values["app.firestoreDatabase"] = build("history", r'name\s*=\s*"(fs-[^"]+)"')
    return values


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_the_real_names_match_the_patterns_of_the_registration(env: str) -> None:
    folder = os.environ.get("REGISTRATIONS_DIR", "")
    if not folder:
        pytest.skip("REGISTRATIONS_DIR is not set: the registration lives in a private repository")
    text = (Path(folder) / f"{env}.json").read_text(encoding="utf-8")
    patterns = json.loads(text)["applications"]["calculator"]["gitopsValues"]
    assert set(patterns) == published_keys(env)
    for key, value in real_values(env).items():
        pattern = patterns[key].replace("{projectId}", "example-project")
        assert re.fullmatch(pattern.strip("^$"), value), (key, value, pattern)


# --------------------------------------------------------------------------------------------- scan of the image
def finding(name: str, severity: str, fix: bool = True, field: str = "effectiveSeverity") -> dict[str, Any]:
    return {"vulnerability": {"shortDescription": name, field: severity, "fixAvailable": fix}}


def state(value: str) -> dict[str, Any]:
    return {"discovery": {"analysisStatus": value}}


@pytest.fixture
def scan(monkeypatch: pytest.MonkeyPatch) -> list[list[dict[str, Any]]]:
    """Answers of the service, one list of records for each question; the last one repeats."""
    answers: list[list[dict[str, Any]]] = []

    def answer(project: str, image: str, token: str) -> list[dict[str, Any]]:
        assert (project, image, token) == ("example-project", IMAGE, "t")
        return answers.pop(0) if len(answers) > 1 else answers[0]

    monkeypatch.setattr(preflight, "occurrences", answer)
    monkeypatch.setattr(preflight, "gcloud", lambda *_: "t\n")
    monkeypatch.setattr(time, "sleep", lambda _: None)
    return answers


def run_scan(accept: str = "", image: str = IMAGE) -> int:
    return preflight.main(["scan", "--image", image, "--project", "example-project", "--accept", accept])


def test_the_release_waits_for_the_scan(scan: list[Any], capsys: pytest.CaptureFixture[str]) -> None:
    scan += [
        [],
        [state("SCANNING")],
        [state("FINISHED_SUCCESS"), finding("A-1", "MEDIUM"), finding("A-2", "HIGH", False)],
    ]
    assert run_scan() == 0
    assert "accepted by the owner: none" in capsys.readouterr().out


@pytest.mark.parametrize("field", ["effectiveSeverity", "severity"])
@pytest.mark.parametrize("severity", ["HIGH", "CRITICAL"])
def test_a_serious_finding_with_a_fix_stops_the_release(
    scan: list[Any], capsys: pytest.CaptureFixture[str], severity: str, field: str
) -> None:
    scan.append([state("FINISHED_SUCCESS"), finding("A-1", severity, field=field), finding("A-2", "HIGH")])
    assert run_scan("A-2") == 1
    assert f"A-1 ({severity})" in capsys.readouterr().err
    assert run_scan("A-1, A-2") == 0
    assert "accepted by the owner: A-1, A-2" in capsys.readouterr().out


@pytest.mark.parametrize("status", ["PENDING", "FINISHED_FAILED", "FINISHED_UNSUPPORTED"])
def test_no_result_is_not_a_good_result(scan: list[Any], status: str) -> None:
    scan.append([state(status)])
    assert run_scan() == 1


def test_an_image_without_digest_is_refused(scan: list[Any]) -> None:
    assert run_scan(image="example/calculator:latest") == 1


def test_every_page_of_the_scan_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = [{"occurrences": [{"a": 1}], "nextPageToken": "n"}, {"occurrences": [{"a": 2}]}]
    asked: list[str] = []

    def urlopen(request: Any, timeout: int) -> io.BytesIO:
        asked.append(request.full_url)
        return io.BytesIO(json.dumps(pages[len(asked) - 1]).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert preflight.occurrences("example-project", IMAGE, "t") == [{"a": 1}, {"a": 2}]
    assert "pageToken=n" in asked[1] and "example-project/occurrences" in asked[0]


@pytest.mark.parametrize("error", [urllib.error.HTTPError("u", 403, "m", None, None), OSError()])  # type: ignore[arg-type]
def test_a_scan_that_cannot_be_read_stops(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    def urlopen(*_: Any, **__: Any) -> None:
        raise error

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(preflight.PreflightError, match="could not be read"):
        preflight.occurrences("example-project", IMAGE, "t")


def test_a_failed_command_shows_its_name_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tool = tmp_path / "gcloud"
    tool.write_text('#!/bin/sh\n[ "$1" = ok ] && echo fine && exit 0\necho private >&2; exit 1\n', encoding="utf-8")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    assert preflight.gcloud("ok") == "fine\n"
    with pytest.raises(preflight.PreflightError, match="^gcloud storage cat failed$"):
        preflight.gcloud("storage", "cat", "gs://private")
