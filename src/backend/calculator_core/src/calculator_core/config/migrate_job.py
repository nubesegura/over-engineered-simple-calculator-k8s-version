"""Migrate command: schema, group role and application user, with the master credential.

It connects straight to the database instance (not the proxy) over TLS verify-full. Both
secrets are read at run time; no password is printed or logged, and a failure is reported by
its type only. The connection carries a connect, a lock and a statement timeout. The whole run
(secret fetch, connection and every file) also shares one total time budget that sits inside the
deadline of the Job: the lock and statement timeouts of each file are capped by what is left of
it. A timeout, or the budget, ends the run with a line that names it.
"""

import json
import logging
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import boto3
import psycopg
from botocore.config import Config

from calculator_core.adapters.outbound.aws_errors import describe_error
from calculator_core.adapters.outbound.migrations import apply_migrations, ensure_application_user
from calculator_core.config.observability import configure_logging
from calculator_core.config.settings import SettingsError

logger = logging.getLogger(__name__)

DEFAULT_MIGRATIONS_DIRECTORY = "/app/migrations"
# Seconds. The deadline is the Job activeDeadlineSeconds of the chart; timeouts stay below it.
DEFAULT_DEADLINE_SECONDS = 100
_TIMEOUT_SETTINGS = (
    ("MIGRATE_CONNECT_TIMEOUT_SECONDS", 10),
    ("MIGRATE_LOCK_TIMEOUT_SECONDS", 30),
    ("MIGRATE_STATEMENT_TIMEOUT_SECONDS", 60),
)
# Seconds kept free at the end of the Job deadline so the failure line is written before the kill.
_BUDGET_MARGIN_SECONDS = 5
# Secrets Manager calls: two secrets, at most two attempts each.
_SECRETS_COUNT = 2
_SECRETS_CONFIG = Config(connect_timeout=5, read_timeout=10, retries={"max_attempts": 2})
_REQUIRED = (
    "AWS_REGION",
    "MASTER_SECRET_ARN",
    "APP_SECRET_ARN",
    "DB_INSTANCE_HOST",
    "DB_NAME",
    "SSL_ROOT_CERT",
)


@dataclass(frozen=True)
class MigrateSettings:
    aws_region: str
    master_secret_arn: str
    app_secret_arn: str
    db_host: str
    db_port: int
    db_name: str
    ssl_root_cert: str
    migrations_directory: Path
    connect_timeout_seconds: int
    lock_timeout_seconds: int
    statement_timeout_seconds: int
    deadline_seconds: int

    @property
    def budget_seconds(self) -> int:
        """Total time of the run: the Job deadline minus the margin for the failure line."""
        return max(self.deadline_seconds - _BUDGET_MARGIN_SECONDS, 1)


class BudgetExceededError(Exception):
    """The run used its total time budget."""

    def __init__(self, budget_seconds: int) -> None:
        super().__init__(f"total time budget of {budget_seconds} seconds exceeded")
        self.budget_seconds = budget_seconds


class TimeBudget:
    """Monotonic countdown shared by the secret fetch, the connection and every file."""

    def __init__(self, seconds: int, clock: Callable[[], float] | None = None) -> None:
        self._seconds = seconds
        self._clock = clock or time.monotonic
        self._started = self._clock()

    def remaining_seconds(self) -> float:
        return self._seconds - (self._clock() - self._started)

    def expired(self) -> bool:
        return self.remaining_seconds() <= 0

    def check(self) -> None:
        if self.expired():
            raise BudgetExceededError(self._seconds)


def secrets_fetch_worst_case_seconds() -> int:
    """Longest time the two secret reads can take: every attempt runs to its timeouts."""
    config = _SECRETS_CONFIG
    attempts = int(config.retries["max_attempts"])
    return int(_SECRETS_COUNT * (config.connect_timeout + config.read_timeout) * attempts)


def load_migrate_settings(env: Mapping[str, str]) -> MigrateSettings:
    problems = [f"{name} is required" for name in _REQUIRED if not env.get(name, "").strip()]
    port = env.get("DB_PORT", "").strip() or "5432"
    if not (port.isascii() and port.isdigit() and 0 < int(port) < 65536):
        problems.append("DB_PORT must be a number between 1 and 65535")
    deadline = _seconds(env, "MIGRATE_DEADLINE_SECONDS", DEFAULT_DEADLINE_SECONDS, None, problems)
    budget = max(deadline - _BUDGET_MARGIN_SECONDS, 1)
    connect, lock, statement = (
        _seconds(env, name, default, budget, problems) for name, default in _TIMEOUT_SETTINGS
    )
    fixed = secrets_fetch_worst_case_seconds() + connect
    if fixed >= budget:
        problems.append(
            f"the secret fetch ({secrets_fetch_worst_case_seconds()} seconds at worst) and "
            f"MIGRATE_CONNECT_TIMEOUT_SECONDS ({connect}) must leave room inside the total "
            f"budget of {budget} seconds (MIGRATE_DEADLINE_SECONDS minus {_BUDGET_MARGIN_SECONDS})"
        )
    if problems:
        raise SettingsError("Invalid configuration: " + "; ".join(problems) + ".")
    return MigrateSettings(
        aws_region=env["AWS_REGION"].strip(),
        master_secret_arn=env["MASTER_SECRET_ARN"].strip(),
        app_secret_arn=env["APP_SECRET_ARN"].strip(),
        db_host=env["DB_INSTANCE_HOST"].strip(),
        db_port=int(port),
        db_name=env["DB_NAME"].strip(),
        ssl_root_cert=env["SSL_ROOT_CERT"].strip(),
        migrations_directory=Path(env.get("MIGRATIONS_DIRECTORY", DEFAULT_MIGRATIONS_DIRECTORY)),
        connect_timeout_seconds=connect,
        lock_timeout_seconds=lock,
        statement_timeout_seconds=statement,
        deadline_seconds=deadline,
    )


def _seconds(
    env: Mapping[str, str], name: str, default: int, limit: int | None, problems: list[str]
) -> int:
    """Positive whole seconds, below `limit` when given; a problem is recorded."""
    text = env.get(name, "").strip()
    if not text:
        return default
    if not (text.isascii() and text.isdigit() and int(text) > 0):
        problems.append(f"{name} must be a positive whole number of seconds")
        return default
    if limit is not None and int(text) >= limit:
        problems.append(f"{name} must be below the total budget of {limit} seconds")
        return default
    return int(text)


def timeout_options(settings: MigrateSettings) -> str:
    """Server options of the migrate session: lock and statement timeouts, in milliseconds."""
    return (
        f"-c lock_timeout={settings.lock_timeout_seconds * 1000} "
        f"-c statement_timeout={settings.statement_timeout_seconds * 1000}"
    )


def timeout_name(error: BaseException) -> str | None:
    """Name of the timeout that ended the run, or None when the failure is something else."""
    if isinstance(error, psycopg.errors.LockNotAvailable):
        return "lock_timeout"
    if isinstance(error, psycopg.errors.QueryCanceled):
        return "statement_timeout"
    # Client-side failure (no SQLSTATE from the server) whose libpq text says the connect timed out.
    if (
        isinstance(error, psycopg.OperationalError)
        and error.sqlstate is None
        and "timeout expired" in str(error)
    ):
        return "connect_timeout"
    return None


def _limit_session(connection: Any, settings: MigrateSettings, budget: TimeBudget) -> None:
    """Check the budget, then cap the lock and statement timeouts by what is left of it."""
    budget.check()
    remaining_ms = int(budget.remaining_seconds() * 1000)
    # set_config takes text: a bound Python int reaches the server as a number and matches no
    # function.
    connection.execute(
        "SELECT set_config('lock_timeout', %s, false), set_config('statement_timeout', %s, false)",
        (
            str(min(settings.lock_timeout_seconds * 1000, remaining_ms)),
            str(min(settings.statement_timeout_seconds * 1000, remaining_ms)),
        ),
    )


def run_migrations(
    settings: MigrateSettings, secrets_client: Any, budget: TimeBudget | None = None
) -> list[str]:
    """Apply the pending files and make sure the application user exists.

    Raises BudgetExceededError when the total budget runs out, also when the server timeout that
    fired is the cap derived from that budget.
    """
    budget = budget or TimeBudget(settings.budget_seconds)
    try:
        return _run(settings, secrets_client, budget)
    except (psycopg.errors.QueryCanceled, psycopg.errors.LockNotAvailable) as error:
        if budget.expired():
            raise BudgetExceededError(settings.budget_seconds) from error
        raise


def _run(settings: MigrateSettings, secrets_client: Any, budget: TimeBudget) -> list[str]:
    master = _read_secret(secrets_client, settings.master_secret_arn)
    application = _read_secret(secrets_client, settings.app_secret_arn)
    budget.check()
    connect_timeout = max(1, min(settings.connect_timeout_seconds, int(budget.remaining_seconds())))
    with psycopg.connect(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=master["username"],
        password=master["password"],
        sslmode="verify-full",
        sslrootcert=settings.ssl_root_cert,
        autocommit=True,
        connect_timeout=connect_timeout,
        options=timeout_options(settings),
    ) as connection:

        def before_file() -> None:
            _limit_session(connection, settings, budget)

        applied = apply_migrations(connection, settings.migrations_directory, before_file)
        before_file()
        created = ensure_application_user(
            connection, application["username"], application["password"]
        )
    logger.info("Application user %s.", "created" if created else "already present")
    return applied


def run_migrate(env: Mapping[str, str] | None = None) -> int:
    """Entry of the `migrate` command; returns the process exit code."""
    values = os.environ if env is None else env
    configure_logging("calculator-migrate", values.get("ENVIRONMENT", "unknown"))
    try:
        settings = load_migrate_settings(values)
        client = boto3.client(
            "secretsmanager", region_name=settings.aws_region, config=_SECRETS_CONFIG
        )
        applied = run_migrations(settings, client)
    except SettingsError as error:
        logger.error("%s", error)
        return 1
    except BudgetExceededError as error:
        logger.error("Migration failed: %s.", error)
        return 1
    except Exception as error:
        timeout = timeout_name(error)
        if timeout is not None:
            logger.error("Migration failed: %s reached.", timeout)
            return 1
        # Type, AWS code and operation only: messages are not guaranteed to be free of secrets.
        logger.error("Migration failed (%s).", describe_error(error))
        return 1
    logger.info("Migration finished; %d file(s) applied.", len(applied))
    return 0


def _read_secret(client: Any, secret_id: str) -> dict[str, str]:
    secret = json.loads(client.get_secret_value(SecretId=secret_id)["SecretString"])
    return {"username": secret["username"], "password": secret["password"]}
