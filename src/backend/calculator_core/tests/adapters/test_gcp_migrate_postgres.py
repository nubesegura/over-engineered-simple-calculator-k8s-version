"""The Google `migrate` command on a real PostgreSQL, run by a user that cannot create roles.

Only the access token is faked (a password here) and TLS is switched off: the throwaway server
has none. Marker `postgres`; skipped without `TEST_DATABASE_URL`.
"""

import os
import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from calculator_core.application.ports.credentials_provider import DatabaseCredentials
from calculator_core.config import gcp_migrate_job

DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
BACKEND = Path(__file__).resolve().parents[3]
DATABASE = "test_gcp_calculator"
MIGRATE, CALC, HISTORY, INGEST = (f"test_gcp_{name}@example.test" for name in "mchi")
PASSWORD = secrets.token_hex(16)
USERS = (MIGRATE, CALC, HISTORY, INGEST)
ENV = {
    "CLOUD_PROVIDER": "gcp",
    "DB_HOST": "db.internal",
    "DB_NAME": DATABASE,
    "DB_USER": MIGRATE,
    "DB_USER_CALC": CALC,
    "DB_USER_HISTORY": HISTORY,
    "DB_USER_INGEST": INGEST,
    "SSL_ROOT_CERT": "unused-without-tls",
    "MIGRATIONS_DIRECTORY": str(BACKEND / "migrations"),
    "GCP_MIGRATIONS_DIRECTORY": str(BACKEND / "migrations-gcp"),
}
INSERT = (
    "INSERT INTO calculations (calculation_id, operation, operand_a, operand_b, result,"
    " occurred_at) VALUES (gen_random_uuid(), 'add', 1, 1, 2, now())"
)


class Password:
    def get(self) -> DatabaseCredentials:
        return DatabaseCredentials(MIGRATE, PASSWORD)

    refresh = get


def test_every_shared_migration_is_classified() -> None:
    """A new shared file must be added to the Google job or be known as AWS only."""
    shared = {path.name for path in (BACKEND / "migrations").glob("*.sql")}

    assert shared == {*gcp_migrate_job.SHARED_FILES, "0002_group_role.sql"}


def test_the_settings_name_every_missing_variable(capsys: pytest.CaptureFixture[str]) -> None:
    assert gcp_migrate_job.run_migrate({"DB_PORT": "x"}) == 1

    output = capsys.readouterr().out
    for name in ("DB_HOST", "DB_USER_CALC", "DB_USER_HISTORY", "DB_USER_INGEST", "DB_PORT"):
        assert name in output


def test_a_failure_is_logged_by_type_only(capsys: pytest.CaptureFixture[str]) -> None:
    class Refused:
        def get(self) -> DatabaseCredentials:
            raise RuntimeError("password=hunter2")

        refresh = get

    assert gcp_migrate_job.run_migrate(ENV, Refused()) == 1

    output = capsys.readouterr().out
    assert "RuntimeError" in output
    assert "hunter2" not in output


def _drop_all(admin: psycopg.Connection[Any]) -> None:
    admin.execute(
        sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(DATABASE))
    )
    for user in USERS:
        admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(user)))


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, str]]:
    if not DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    parts = conninfo_to_dict(DATABASE_URL)
    real_connect = psycopg.connect

    def without_tls(*args: Any, **kwargs: Any) -> psycopg.Connection[Any]:
        assert kwargs["sslmode"] == "verify-full"
        return real_connect(*args, **{**kwargs, "sslmode": "disable"})

    monkeypatch.setattr(psycopg, "connect", without_tls)
    with real_connect(DATABASE_URL, autocommit=True) as admin:
        _drop_all(admin)
        for user in USERS:
            admin.execute(
                sql.SQL("CREATE ROLE {} LOGIN NOCREATEROLE PASSWORD {}").format(
                    sql.Identifier(user), sql.Literal(PASSWORD)
                )
            )
        admin.execute(
            sql.SQL("CREATE DATABASE {} OWNER {}").format(
                sql.Identifier(DATABASE), sql.Identifier(MIGRATE)
            )
        )
        yield {**ENV, "DB_HOST": str(parts["host"]), "DB_PORT": str(parts.get("port", "5432"))}
        _drop_all(admin)


@pytest.mark.postgres
def test_the_migration_grants_each_user_what_it_needs_and_runs_twice(
    server: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    def as_user(user: str, statement: str) -> None:
        conninfo = make_conninfo(
            host=server["DB_HOST"],
            port=server["DB_PORT"],
            dbname=DATABASE,
            user=user,
            password=PASSWORD,
        )
        with psycopg.Connection.connect(conninfo, autocommit=True) as connection:
            connection.execute(sql.SQL(statement))

    for _ in range(2):
        assert gcp_migrate_job.run_migrate(server, Password()) == 0
    assert "1 file(s) applied" in capsys.readouterr().out

    for writer in (CALC, INGEST):
        as_user(writer, INSERT)
        as_user(writer, "SELECT 1 FROM calculations")
    as_user(HISTORY, "SELECT 1 FROM calculations")
    refused = [(HISTORY, INSERT)]
    for user in (CALC, HISTORY, INGEST):
        refused += [
            (user, "UPDATE calculations SET result = 0"),
            (user, "DELETE FROM calculations"),
            (user, "CREATE TABLE other (x int)"),
        ]
    for user, statement in refused:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_user(user, statement)
