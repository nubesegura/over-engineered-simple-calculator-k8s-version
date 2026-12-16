# ruff: noqa: S105 - throwaway test passwords
"""Timeouts of the migrate connection (spec 002, design 8.6): settings, options, failure line."""

import json
from typing import Any

import boto3
import psycopg
import pytest

from calculator_core.config import migrate_job
from calculator_core.config.settings import SettingsError

ENV = {
    "AWS_REGION": "us-east-2",
    "MASTER_SECRET_ARN": "arn:aws:secretsmanager:us-east-2:000000000000:secret:master",
    "APP_SECRET_ARN": "arn:aws:secretsmanager:us-east-2:000000000000:secret:app",
    "DB_INSTANCE_HOST": "db.instance.internal",
    "DB_NAME": "calculator",
    "SSL_ROOT_CERT": "/app/db-trust-bundle.pem",
}


class FakeSecrets:
    def get_secret_value(self, SecretId: str) -> dict[str, str]:  # noqa: N803 - boto3 parameter name
        return {"SecretString": json.dumps({"username": "u", "password": "hunter2"})}


def test_defaults_are_ten_thirty_and_sixty_seconds_under_a_hundred_second_deadline() -> None:
    settings = migrate_job.load_migrate_settings(ENV)

    assert (settings.connect_timeout_seconds, settings.lock_timeout_seconds) == (10, 30)
    assert settings.statement_timeout_seconds == 60
    assert settings.deadline_seconds == 100


def test_values_come_from_the_environment() -> None:
    env = {
        **ENV,
        "MIGRATE_CONNECT_TIMEOUT_SECONDS": "5",
        "MIGRATE_LOCK_TIMEOUT_SECONDS": "7",
        "MIGRATE_STATEMENT_TIMEOUT_SECONDS": "9",
    }

    settings = migrate_job.load_migrate_settings(env)

    assert (settings.connect_timeout_seconds, settings.lock_timeout_seconds) == (5, 7)
    assert settings.statement_timeout_seconds == 9


@pytest.mark.parametrize(
    "name",
    [
        "MIGRATE_CONNECT_TIMEOUT_SECONDS",
        "MIGRATE_LOCK_TIMEOUT_SECONDS",
        "MIGRATE_STATEMENT_TIMEOUT_SECONDS",
    ],
)
@pytest.mark.parametrize("value", ["0", "-1", "abc", "100", "250"])
def test_a_timeout_that_is_not_positive_or_not_below_the_deadline_is_refused(
    name: str, value: str
) -> None:
    with pytest.raises(SettingsError) as raised:
        migrate_job.load_migrate_settings({**ENV, name: value})

    assert name in str(raised.value)


def test_the_connection_gets_the_three_timeouts(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class FakeConnection:
        def __enter__(self) -> FakeConnection:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    def connect(**kwargs: Any) -> FakeConnection:
        seen.update(kwargs)
        return FakeConnection()

    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setattr(migrate_job, "apply_migrations", lambda connection, directory: [])
    monkeypatch.setattr(migrate_job, "ensure_application_user", lambda *args: False)

    migrate_job.run_migrations(migrate_job.load_migrate_settings(ENV), FakeSecrets())

    assert seen["connect_timeout"] == 10
    assert seen["options"] == "-c lock_timeout=30000 -c statement_timeout=60000"


@pytest.mark.parametrize(
    ("error", "name"),
    [
        (psycopg.errors.LockNotAvailable("password=hunter2"), "lock_timeout"),
        (psycopg.errors.QueryCanceled("password=hunter2"), "statement_timeout"),
        (
            psycopg.OperationalError("connection failed: timeout expired password=hunter2"),
            "connect_timeout",
        ),
    ],
)
def test_a_timeout_ends_the_job_with_a_line_that_names_it_and_nothing_else(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
    name: str,
) -> None:
    def fail(**kwargs: Any) -> None:
        raise error

    monkeypatch.setattr(psycopg, "connect", fail)
    monkeypatch.setattr(boto3, "client", lambda *args, **kwargs: FakeSecrets())

    assert migrate_job.run_migrate(ENV) == 1

    output = capsys.readouterr().out
    assert name in output
    assert "hunter2" not in output
    assert "db.instance.internal" not in output


def test_an_other_connection_failure_is_not_reported_as_a_timeout(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(**kwargs: Any) -> None:
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(psycopg, "connect", fail)
    monkeypatch.setattr(boto3, "client", lambda *args, **kwargs: FakeSecrets())

    assert migrate_job.run_migrate(ENV) == 1

    assert "timeout" not in capsys.readouterr().out


def test_a_non_ascii_digit_is_a_settings_problem_not_a_crash() -> None:
    with pytest.raises(SettingsError, match="MIGRATE_LOCK_TIMEOUT_SECONDS must be a positive"):
        migrate_job.load_migrate_settings({**ENV, "MIGRATE_LOCK_TIMEOUT_SECONDS": "\u00b2"})


def test_the_secrets_client_is_bounded_below_the_job_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: dict[str, Any] = {}

    def client(*args: Any, **kwargs: Any) -> FakeSecrets:
        created.update(kwargs)
        return FakeSecrets()

    monkeypatch.setattr(boto3, "client", client)

    def fail(**kwargs: Any) -> None:
        raise psycopg.OperationalError("x")

    monkeypatch.setattr(psycopg, "connect", fail)

    migrate_job.run_migrate(ENV)

    config = created["config"]
    attempts = config.retries["max_attempts"]
    assert (config.connect_timeout, config.read_timeout, attempts) == (5, 10, 2)
    worst_case = 2 * (config.connect_timeout + config.read_timeout) * attempts
    assert worst_case < migrate_job.DEFAULT_DEADLINE_SECONDS
