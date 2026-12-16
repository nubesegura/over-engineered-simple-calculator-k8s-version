"""Lock timeout of the migrate session on a real PostgreSQL (marker `postgres`)."""

import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

from calculator_core.adapters.outbound.migrations import LOCK_KEY, apply_migrations
from calculator_core.config.migrate_job import load_migrate_settings, timeout_options

DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL is not set"),
]

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"
ENV = {
    "AWS_REGION": "us-east-2",
    "MASTER_SECRET_ARN": "m",
    "APP_SECRET_ARN": "a",
    "DB_INSTANCE_HOST": "h",
    "DB_NAME": "d",
    "SSL_ROOT_CERT": "c",
    "MIGRATE_LOCK_TIMEOUT_SECONDS": "1",
}


@pytest.fixture
def clean() -> Iterator[None]:
    assert DATABASE_URL
    with psycopg.connect(DATABASE_URL, autocommit=True) as admin:
        admin.execute("DROP TABLE IF EXISTS calculations, schema_migrations")
    yield
    with psycopg.connect(DATABASE_URL, autocommit=True) as admin:
        admin.execute("DROP TABLE IF EXISTS calculations, schema_migrations")


def _session(options: str) -> psycopg.Connection[Any]:
    assert DATABASE_URL
    return psycopg.connect(DATABASE_URL, autocommit=True, options=options)


@pytest.mark.usefixtures("clean")
def test_a_held_lock_fails_the_run_within_the_lock_timeout_and_a_second_run_succeeds() -> None:
    options = timeout_options(load_migrate_settings(ENV))
    assert DATABASE_URL
    with psycopg.connect(DATABASE_URL) as holder:  # a transaction keeps the lock
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
        started = time.monotonic()
        with _session(options) as blocked, pytest.raises(psycopg.errors.LockNotAvailable):
            apply_migrations(blocked, MIGRATIONS_DIR)
        assert time.monotonic() - started < 5
        holder.rollback()

    with _session(options) as retry:
        assert apply_migrations(retry, MIGRATIONS_DIR)
