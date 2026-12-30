"""Each cloud starts without the libraries of the other: the provider is chosen before importing."""

import importlib
import json
import logging
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

import calculator_core
from calculator_core.config import cli, http_service, ingest_worker
from calculator_core.config.observability import JsonFormatter
from calculator_core.config.settings import load_settings
from tests.unit.test_settings_gcp import AWS, FIRESTORE, INGEST

AWS_LIBRARIES = ("boto3", "botocore", "s3transfer")
GOOGLE_AND_TOKEN_LIBRARIES = ("google", "grpc", "jwt", "requests")


def _run_blocked(blocked: tuple[str, ...], code: str) -> None:
    prelude = f"import sys\nfor name in {blocked!r}: sys.modules[name] = None\n"
    result = subprocess.run(  # noqa: S603 - our own interpreter and code
        [sys.executable, "-c", prelude + code],
        env={**os.environ, "PYTHONPATH": str(Path(calculator_core.__file__).parents[1])},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_the_aws_start_needs_no_google_or_token_library() -> None:
    _run_blocked(
        GOOGLE_AND_TOKEN_LIBRARIES,
        f"""
from calculator_core.config import cli, container, http_service, ingest_worker, migrate_job
from calculator_core.config.settings import load_settings
wired = container.Container(load_settings("add", {json.dumps(AWS)}), None, None, None)
http_service.build_service_app(wired)
""",
    )


def test_the_google_start_needs_no_aws_library() -> None:
    _run_blocked(
        AWS_LIBRARIES,
        f"""
from calculator_core.config import cli, http_service, ingest_worker
from calculator_core.config.observability import configure_logging
from calculator_core.config.settings import load_settings
from calculator_core.config.wiring import Container
configure_logging("calculator-add", "dev", severity=True)
try:
    raise ValueError("x")
except ValueError:
    import logging
    logging.getLogger("t").exception("failed")
wired = Container(load_settings("add", {json.dumps(FIRESTORE)}), None, None, None)
http_service.build_service_app(wired)
""",
    )


@pytest.mark.parametrize(
    ("env", "module"), [(AWS, "container"), (FIRESTORE, "gcp_container")], ids=["aws", "gcp"]
)
def test_each_provider_uses_its_own_wiring(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], module: str
) -> None:
    monkeypatch.setattr(signal, "signal", lambda *args: None)
    imported = _fake_imports(monkeypatch)
    ingest_env = (
        INGEST if env is FIRESTORE else {**AWS, "INGEST_QUEUE_URL": "q", "INGEST_BUCKET": "b"}
    )

    assert ingest_worker.run_ingest_worker(ingest_env) == 0
    http_service.build_container(load_settings("add", env))
    assert imported == [f"calculator_core.config.{module}"] * 2


@pytest.mark.parametrize(
    ("provider", "module"), [("aws", "migrate_job"), ("gcp", "gcp_migrate_job")]
)
def test_each_provider_has_its_own_migration_job(
    monkeypatch: pytest.MonkeyPatch, provider: str, module: str
) -> None:
    imported = _fake_imports(monkeypatch)
    monkeypatch.setenv("CLOUD_PROVIDER", provider)

    assert cli.main(["migrate"]) == 0
    assert imported == [f"calculator_core.config.{module}"]


def test_migrate_with_an_unknown_provider_exits_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CLOUD_PROVIDER", "azure")

    assert cli.main(["migrate"]) == 1
    assert "CLOUD_PROVIDER" in capsys.readouterr().err


@pytest.mark.parametrize("severity", [False, True])
def test_severity_is_written_only_for_google(severity: bool) -> None:
    record = logging.LogRecord("t", logging.ERROR, __file__, 1, "boom", None, None)

    entry = json.loads(JsonFormatter("calculator-add", "dev", severity=severity).format(record))

    assert entry.get("severity") == ("ERROR" if severity else None)
    assert entry["level"] == "ERROR"


def _fake_imports(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    imported: list[str] = []

    class Module:
        def run_migrate(self) -> int:
            return 0

        def build_ingest_worker(self, settings: object) -> Module:
            return self

        def build_container(self, settings: object) -> None:
            return None

        def run_forever(self, stop: object) -> None:
            return None

    def fake(name: str) -> Module:
        imported.append(name)
        return Module()

    monkeypatch.setattr(importlib, "import_module", fake)
    monkeypatch.setattr(ingest_worker, "configure_logging", lambda *args, **kwargs: None)
    return imported
