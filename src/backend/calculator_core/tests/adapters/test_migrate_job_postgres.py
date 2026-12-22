# ruff: noqa: S105 - throwaway test passwords
"""The whole `migrate` command on a real PostgreSQL that resembles RDS (marker `postgres`).

The master role is not a superuser (LOGIN CREATEROLE CREATEDB, owner of the database), as the
RDS master user. Only Secrets Manager is faked, and TLS is switched off (the throwaway server
has none); every statement is real.
"""

import json
import os
import secrets
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import boto3
import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg_pool import ConnectionPool

from calculator_core.adapters.outbound.migrations import GROUP_ROLE
from calculator_core.adapters.outbound.postgres_repository import PostgresCalculationRepository
from calculator_core.config import migrate_job
from calculator_core.domain.calculation import Calculation
from calculator_core.domain.history import HistoryCursor
from calculator_core.domain.operation import Operation
from tests.fakes import FIXED_NOW

DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL is not set"),
]

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"
DATABASE = "test_rds_calculator"
MASTER = "test_rds_master"
APP_USER = "test_rds_calc_app"
MASTER_PASSWORD = secrets.token_hex(16)
APP_PASSWORD = secrets.token_hex(16)


def _drop_all(admin: psycopg.Connection[Any]) -> None:
    admin.execute(
        sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(DATABASE))
    )
    # The group role is global to the server: one left by another test would not be the master's.
    for role in (APP_USER, GROUP_ROLE, MASTER):
        if admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
            admin.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


@dataclass
class Rds:
    """The throwaway instance, seen by the command, the application and the test."""

    env: dict[str, str]

    def conninfo(self, user: str, password: str) -> str:
        return make_conninfo(
            host=self.env["DB_INSTANCE_HOST"],
            port=self.env["DB_PORT"],
            dbname=DATABASE,
            user=user,
            password=password,
        )


class FakeSecrets:
    def get_secret_value(self, SecretId: str) -> dict[str, str]:  # noqa: N803 - boto3 parameter name
        username, password = {
            "master": (MASTER, MASTER_PASSWORD),
            "app": (APP_USER, APP_PASSWORD),
        }[SecretId]
        return {"SecretString": json.dumps({"username": username, "password": password})}


@pytest.fixture
def rds(monkeypatch: pytest.MonkeyPatch) -> Iterator[Rds]:
    assert DATABASE_URL
    server = conninfo_to_dict(DATABASE_URL)
    real_connect = psycopg.connect

    def without_tls(*args: Any, **kwargs: Any) -> psycopg.Connection[Any]:
        if kwargs.get("sslmode") == "verify-full":
            kwargs["sslmode"] = "disable"
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(psycopg, "connect", without_tls)
    monkeypatch.setattr(boto3, "client", lambda *args, **kwargs: FakeSecrets())
    with real_connect(DATABASE_URL, autocommit=True) as admin:
        _drop_all(admin)
        admin.execute(
            sql.SQL("CREATE ROLE {} LOGIN CREATEROLE CREATEDB PASSWORD {}").format(
                sql.Identifier(MASTER), sql.Literal(MASTER_PASSWORD)
            )
        )
        admin.execute(
            sql.SQL("CREATE DATABASE {} OWNER {}").format(
                sql.Identifier(DATABASE), sql.Identifier(MASTER)
            )
        )
        yield Rds(
            env={
                "AWS_REGION": "us-east-2",
                "MASTER_SECRET_ARN": "master",
                "APP_SECRET_ARN": "app",
                "DB_INSTANCE_HOST": str(server.get("host", "localhost")),
                "DB_PORT": str(server.get("port", "5432")),
                "DB_NAME": DATABASE,
                "SSL_ROOT_CERT": "unused-without-tls",
                "MIGRATIONS_DIRECTORY": str(MIGRATIONS_DIR),
            }
        )
        _drop_all(admin)


def _state(rds: Rds) -> list[Any]:
    """What a second run must leave as it was: versions, password verifier and memberships."""
    assert DATABASE_URL
    with psycopg.connect(make_conninfo(DATABASE_URL, dbname=DATABASE)) as admin:
        return [
            admin.execute("SELECT * FROM schema_migrations ORDER BY version").fetchall(),
            admin.execute(
                "SELECT rolpassword FROM pg_authid WHERE rolname = %s", (APP_USER,)
            ).fetchall(),
            admin.execute(
                "SELECT m.roleid::regrole::text, m.member::regrole::text, m.admin_option "
                "FROM pg_auth_members m WHERE m.roleid::regrole::text = ANY(%s) ORDER BY 1, 2",
                ([GROUP_ROLE, APP_USER],),
            ).fetchall(),
        ]


def test_the_first_run_succeeds_and_a_second_run_changes_nothing(
    rds: Rds, capsys: pytest.CaptureFixture[str]
) -> None:
    first = migrate_job.run_migrate(rds.env)
    assert first == 0, capsys.readouterr().out
    assert "2 file(s) applied" in capsys.readouterr().out
    before = _state(rds)

    second = migrate_job.run_migrate(rds.env)

    assert second == 0, capsys.readouterr().out
    assert "0 file(s) applied" in capsys.readouterr().out
    assert _state(rds) == before


def test_the_session_of_the_run_has_the_configured_timeouts(
    rds: Rds, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shutil.copytree(MIGRATIONS_DIR, tmp_path, dirs_exist_ok=True)
    (tmp_path / "9999_probe.sql").write_text(
        "CREATE TABLE probe AS SELECT current_setting('lock_timeout') AS lock_timeout, "
        "current_setting('statement_timeout') AS statement_timeout;",
        encoding="utf-8",
    )
    env = {
        **rds.env,
        "MIGRATIONS_DIRECTORY": str(tmp_path),
        "MIGRATE_LOCK_TIMEOUT_SECONDS": "7",
        "MIGRATE_STATEMENT_TIMEOUT_SECONDS": "13",
    }

    assert migrate_job.run_migrate(env) == 0, capsys.readouterr().out

    with psycopg.connect(rds.conninfo(MASTER, MASTER_PASSWORD)) as master:
        assert master.execute("SELECT * FROM probe").fetchall() == [("7s", "13s")]


def test_the_application_user_does_what_the_service_needs_and_nothing_else(
    rds: Rds, capsys: pytest.CaptureFixture[str]
) -> None:
    assert migrate_job.run_migrate(rds.env) == 0, capsys.readouterr().out
    conninfo = rds.conninfo(APP_USER, APP_PASSWORD)
    one, two = (
        Calculation(
            id=UUID(int=number),
            operation=Operation.ADD,
            operand_a=Decimal(1),
            operand_b=Decimal(2),
            result=Decimal(3),
            occurred_at=FIXED_NOW,
            correlation_id=None,
        )
        for number in (1, 2)
    )

    with pytest.raises(psycopg.OperationalError, match="authentication failed"):
        psycopg.connect(rds.conninfo(APP_USER, "wrong-password"))
    with ConnectionPool(conninfo, min_size=1, max_size=1, open=True) as pool:
        repository = PostgresCalculationRepository(pool)
        assert repository.save(one) is True
        assert repository.save(one) is False
        assert repository.save_many([one, two]) == 1
        assert repository.list_page(1, None) == [two]
        assert repository.list_page(5, HistoryCursor(two.occurred_at, two.id)) == [one]

    with psycopg.connect(conninfo, autocommit=True) as application:
        for forbidden in (
            "CREATE TABLE intruder (id int)",
            "DROP TABLE calculations",
            "TRUNCATE calculations",
            "UPDATE calculations SET result = 0",
            "DELETE FROM calculations",
            "SELECT * FROM schema_migrations",
            "CREATE ROLE intruder",
            f"SET ROLE {MASTER}",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                application.execute(forbidden.encode())
        attributes = application.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
            "FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        groups = application.execute(
            "SELECT roleid::regrole::text FROM pg_auth_members WHERE member = current_user::regrole"
        ).fetchall()
    assert attributes == (False, False, False, False, False)
    assert groups == [(GROUP_ROLE,)]
