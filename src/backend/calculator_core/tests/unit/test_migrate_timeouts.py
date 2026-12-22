# ruff: noqa: S105 - throwaway test passwords
"""Timeouts of the migrate connection (spec 002, design 8.6): settings, options, failure line."""

import json
import time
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

        def execute(self, query: str, params: tuple[Any, ...] = ()) -> None:
            return None

    def connect(**kwargs: Any) -> FakeConnection:
        seen.update(kwargs)
        return FakeConnection()

    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setattr(
        migrate_job, "apply_migrations", lambda connection, directory, before_file=None: []
    )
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


def test_a_server_error_with_timeout_text_is_not_reported_as_a_connect_timeout() -> None:
    error = psycopg.errors.AdminShutdown("terminating connection: timeout expired")

    assert migrate_job.timeout_name(error) is None


def test_a_non_ascii_digit_is_a_settings_problem_not_a_crash() -> None:
    with pytest.raises(SettingsError, match="MIGRATE_LOCK_TIMEOUT_SECONDS must be a positive"):
        migrate_job.load_migrate_settings({**ENV, "MIGRATE_LOCK_TIMEOUT_SECONDS": "\u00b2"})


def test_the_secrets_client_is_configured_with_bounded_timeouts(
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


def test_the_default_timeouts_fit_the_total_budget_with_room_for_migration_files() -> None:
    settings = migrate_job.load_migrate_settings(ENV)

    fixed = migrate_job.secrets_fetch_worst_case_seconds() + settings.connect_timeout_seconds

    assert fixed == 70
    assert settings.budget_seconds == 95
    assert fixed < settings.budget_seconds


def test_a_deadline_too_short_for_the_secret_fetch_and_connect_is_refused() -> None:
    with pytest.raises(SettingsError) as raised:
        migrate_job.load_migrate_settings({**ENV, "MIGRATE_DEADLINE_SECONDS": "60"})

    assert "MIGRATE_DEADLINE_SECONDS" in str(raised.value)
    assert "total budget of 55 seconds" in str(raised.value)


def test_a_long_connect_timeout_that_overflows_the_budget_is_refused() -> None:
    with pytest.raises(SettingsError, match="MIGRATE_CONNECT_TIMEOUT_SECONDS"):
        migrate_job.load_migrate_settings({**ENV, "MIGRATE_CONNECT_TIMEOUT_SECONDS": "90"})


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_the_budget_counts_down_and_fails_with_a_message_that_names_it() -> None:
    clock = Clock()
    budget = migrate_job.TimeBudget(95, clock)

    clock.now = 40
    assert budget.remaining_seconds() == 55
    budget.check()

    clock.now = 95
    with pytest.raises(migrate_job.BudgetExceededError, match="total time budget of 95 seconds"):
        budget.check()


class RecordingConnection:
    """Stands in for the migrate connection: records the statements of the limit hook."""

    def __init__(self) -> None:
        self.statements: list[tuple[str, tuple[Any, ...]]] = []

    def execute(self, query: str, params: tuple[Any, ...] = ()) -> None:
        self.statements.append((query, params))

    def __enter__(self) -> RecordingConnection:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def _patch_run(
    monkeypatch: pytest.MonkeyPatch,
    connection: RecordingConnection,
    files: int,
    clock: Clock,
    seconds_per_file: float,
) -> None:
    monkeypatch.setattr(psycopg, "connect", lambda **kwargs: connection)

    def apply(conn: Any, directory: Any, before_file: Any = None) -> list[str]:
        for _ in range(files):
            before_file()
            clock.now += seconds_per_file
        return []

    monkeypatch.setattr(migrate_job, "apply_migrations", apply)
    monkeypatch.setattr(migrate_job, "ensure_application_user", lambda *args: False)


def test_each_file_gets_timeouts_capped_by_the_remaining_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Clock()
    connection = RecordingConnection()
    _patch_run(monkeypatch, connection, files=2, clock=clock, seconds_per_file=40)
    settings = migrate_job.load_migrate_settings(ENV)

    migrate_job.run_migrations(settings, FakeSecrets(), migrate_job.TimeBudget(95, clock))

    limits = [params for _, params in connection.statements]
    # 95 s left: configured 30 s lock and 60 s statement; 55 s left: statement capped to 55 s;
    # 15 s left before the application user: both capped to 15 s.
    assert limits == [("30000", "60000"), ("30000", "55000"), ("15000", "15000")]


def test_a_run_that_spends_the_budget_between_files_fails_with_the_budget_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clock = Clock()
    _patch_run(monkeypatch, RecordingConnection(), files=5, clock=clock, seconds_per_file=40)
    monkeypatch.setattr(boto3, "client", lambda *args, **kwargs: FakeSecrets())
    monkeypatch.setattr(time, "monotonic", clock)

    assert migrate_job.run_migrate(ENV) == 1

    output = capsys.readouterr().out
    assert "total time budget of 95 seconds" in output
    assert "hunter2" not in output


def test_a_slow_secret_fetch_fails_before_the_connection_is_opened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Clock()

    class SlowSecrets(FakeSecrets):
        def get_secret_value(self, SecretId: str) -> dict[str, str]:  # noqa: N803
            clock.now += 60
            return super().get_secret_value(SecretId)

    def connect(**kwargs: Any) -> None:
        raise AssertionError("must not connect")

    monkeypatch.setattr(psycopg, "connect", connect)

    with pytest.raises(migrate_job.BudgetExceededError):
        migrate_job.run_migrations(
            migrate_job.load_migrate_settings(ENV), SlowSecrets(), migrate_job.TimeBudget(95, clock)
        )


@pytest.mark.parametrize("error", [psycopg.errors.QueryCanceled, psycopg.errors.LockNotAvailable])
def test_a_timeout_after_the_budget_ran_out_is_reported_as_the_budget(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    clock = Clock()

    def apply(conn: Any, directory: Any, before_file: Any = None) -> list[str]:
        clock.now = 96
        raise error("x")

    monkeypatch.setattr(psycopg, "connect", lambda **kwargs: RecordingConnection())
    monkeypatch.setattr(migrate_job, "apply_migrations", apply)

    with pytest.raises(migrate_job.BudgetExceededError):
        migrate_job.run_migrations(
            migrate_job.load_migrate_settings(ENV), FakeSecrets(), migrate_job.TimeBudget(95, clock)
        )
