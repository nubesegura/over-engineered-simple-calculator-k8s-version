"""Migrate command: schema, group role and application user, with the master credential.

It connects straight to the database instance (not the proxy) over TLS verify-full. Both
secrets are read at run time; no password is printed or logged, and a failure is reported by
its type only. The connection carries a connect, a lock and a statement timeout, all under the
deadline of the Job; a timeout ends the run with a line that names it.
"""

import json
import logging
import os
from collections.abc import Mapping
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
# Secrets Manager calls: two secrets, at most two attempts each, well under the Job deadline.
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


def load_migrate_settings(env: Mapping[str, str]) -> MigrateSettings:
    problems = [f"{name} is required" for name in _REQUIRED if not env.get(name, "").strip()]
    port = env.get("DB_PORT", "").strip() or "5432"
    if not (port.isascii() and port.isdigit() and 0 < int(port) < 65536):
        problems.append("DB_PORT must be a number between 1 and 65535")
    deadline = _seconds(env, "MIGRATE_DEADLINE_SECONDS", DEFAULT_DEADLINE_SECONDS, None, problems)
    connect, lock, statement = (
        _seconds(env, name, default, deadline, problems) for name, default in _TIMEOUT_SETTINGS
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
    env: Mapping[str, str], name: str, default: int, deadline: int | None, problems: list[str]
) -> int:
    """Positive whole seconds, below `deadline` when given; a problem is recorded."""
    text = env.get(name, "").strip()
    if not text:
        return default
    if not (text.isascii() and text.isdigit() and int(text) > 0):
        problems.append(f"{name} must be a positive whole number of seconds")
        return default
    if deadline is not None and int(text) >= deadline:
        problems.append(f"{name} must be below the Job deadline of {deadline} seconds")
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
    if isinstance(error, psycopg.OperationalError) and "timeout expired" in str(error):
        return "connect_timeout"
    return None


def run_migrations(settings: MigrateSettings, secrets_client: Any) -> list[str]:
    """Apply the pending files and make sure the application user exists."""
    master = _read_secret(secrets_client, settings.master_secret_arn)
    application = _read_secret(secrets_client, settings.app_secret_arn)
    with psycopg.connect(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=master["username"],
        password=master["password"],
        sslmode="verify-full",
        sslrootcert=settings.ssl_root_cert,
        autocommit=True,
        connect_timeout=settings.connect_timeout_seconds,
        options=timeout_options(settings),
    ) as connection:
        applied = apply_migrations(connection, settings.migrations_directory)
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
