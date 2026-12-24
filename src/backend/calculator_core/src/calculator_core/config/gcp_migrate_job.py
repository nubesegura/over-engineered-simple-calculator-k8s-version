"""Migrate command on Google Cloud: the shared table definition and the Google grants.

The job signs in as its own IAM user with an access token, over TLS verify-full. There is no
master or application secret and no role is created: the database users already exist. A
failure is reported by its type only.
"""

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg import sql

from calculator_core.adapters.outbound.cloudsql_iam_credentials import default_provider
from calculator_core.adapters.outbound.migrations import apply_files
from calculator_core.application.ports.credentials_provider import CredentialsProvider
from calculator_core.config.observability import configure_logging
from calculator_core.config.settings import SettingsError

logger = logging.getLogger(__name__)

# The shared files that run here; the others create roles and belong to AWS.
SHARED_FILES = ("0001_create_calculations.sql",)
GRANTS_FILE = "0002_grants.sql"
CONNECT_TIMEOUT_SECONDS = 10
SESSION_OPTIONS = "-c lock_timeout=30000 -c statement_timeout=60000"
_REQUIRED = (
    "DB_HOST",
    "DB_NAME",
    "DB_USER",
    "DB_USER_CALC",
    "DB_USER_HISTORY",
    "DB_USER_INGEST",
    "SSL_ROOT_CERT",
)


@dataclass(frozen=True)
class GcpMigrateSettings:
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    calc_user: str
    history_user: str
    ingest_user: str
    ssl_root_cert: str
    shared_directory: Path
    grants_directory: Path


def load_settings(env: Mapping[str, str]) -> GcpMigrateSettings:
    values = {name: env.get(name, "").strip() for name in _REQUIRED}
    problems = [f"{name} is required" for name, value in values.items() if not value]
    port = env.get("DB_PORT", "").strip() or "5432"
    if not (port.isascii() and port.isdigit() and 0 < int(port) < 65536):
        problems.append("DB_PORT must be a number between 1 and 65535")
    if problems:
        raise SettingsError("Invalid configuration: " + "; ".join(problems) + ".")
    return GcpMigrateSettings(
        db_host=values["DB_HOST"],
        db_port=int(port),
        db_name=values["DB_NAME"],
        db_user=values["DB_USER"],
        calc_user=values["DB_USER_CALC"],
        history_user=values["DB_USER_HISTORY"],
        ingest_user=values["DB_USER_INGEST"],
        ssl_root_cert=values["SSL_ROOT_CERT"],
        shared_directory=Path(env.get("MIGRATIONS_DIRECTORY", "/app/migrations")),
        grants_directory=Path(env.get("GCP_MIGRATIONS_DIRECTORY", "/app/migrations-gcp")),
    )


def run_migrations(settings: GcpMigrateSettings, provider: CredentialsProvider) -> list[str]:
    """Apply the pending shared files and repeat the grants."""
    credentials = provider.get()
    with psycopg.connect(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=credentials.username,
        password=credentials.password,
        sslmode="verify-full",
        sslrootcert=settings.ssl_root_cert,
        autocommit=True,
        connect_timeout=CONNECT_TIMEOUT_SECONDS,
        options=SESSION_OPTIONS,
    ) as connection:
        applied = apply_files(
            connection, [settings.shared_directory / name for name in SHARED_FILES]
        )
        # The text comes from our own image; only the user names are filled in, quoted.
        grants = (settings.grants_directory / GRANTS_FILE).read_text(encoding="utf-8")
        with connection.transaction():
            connection.execute(
                sql.SQL(grants).format(
                    calc=sql.Identifier(settings.calc_user),
                    history=sql.Identifier(settings.history_user),
                    ingest=sql.Identifier(settings.ingest_user),
                )
            )
    return applied


def run_migrate(
    env: Mapping[str, str] | None = None, provider: CredentialsProvider | None = None
) -> int:
    """Entry of the `migrate` command; returns the process exit code."""
    values = os.environ if env is None else env
    configure_logging("calculator-migrate", values.get("ENVIRONMENT", "unknown"), severity=True)
    try:
        settings = load_settings(values)
        applied = run_migrations(settings, provider or default_provider(settings.db_user))
    except SettingsError as error:
        logger.error("%s", error)
        return 1
    except Exception as error:
        # Type only: driver messages are not guaranteed to be free of sensitive values.
        logger.error("Migration failed (%s).", type(error).__name__)
        return 1
    logger.info("Migration finished; %d file(s) applied.", len(applied))
    return 0
