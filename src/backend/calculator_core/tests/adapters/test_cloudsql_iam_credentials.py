"""Cloud SQL sign-in: the access token is the password, over verified TLS."""

import logging
from typing import Any

import psycopg
import pytest
from google.auth import exceptions
from psycopg_pool import ConnectionPool

from calculator_core.adapters.outbound import postgres_repository
from calculator_core.adapters.outbound.cloudsql_iam_credentials import (
    CloudSqlIamCredentialsProvider,
)
from calculator_core.application.errors import InfrastructureError


class FakeCredentials:
    def __init__(self) -> None:
        self.valid = False
        self.token: str | None = None
        self.refreshes = 0
        self.fail = False

    def refresh(self, request: object) -> None:
        if self.fail:
            raise exceptions.RefreshError("token-of-nobody")  # type: ignore[no-untyped-call]
        self.refreshes += 1
        self.token, self.valid = f"access-{self.refreshes}", True


def test_the_token_is_reused_while_valid_and_replaced_when_expired_or_rejected() -> None:
    credentials = FakeCredentials()
    provider = CloudSqlIamCredentialsProvider("calc-user", credentials, request=object())

    first = provider.get()
    assert (first.username, first.password) == ("calc-user", "access-1")
    assert provider.get().password == "access-1"  # noqa: S105 - a fake token
    credentials.valid = False
    assert provider.get().password == "access-2"  # noqa: S105 - a fake token
    assert provider.refresh().password == "access-3"  # noqa: S105 - a fake token


def test_a_token_that_cannot_be_obtained_is_an_infrastructure_error_without_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    credentials = FakeCredentials()
    credentials.fail = True

    with pytest.raises(InfrastructureError) as raised:
        CloudSqlIamCredentialsProvider("calc-user", credentials, request=object()).get()

    assert "token-of-nobody" not in str(raised.value) + caplog.text


def test_a_new_connection_uses_the_current_token_and_checks_certificate_and_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    def connect(cls: type[Any], /, conninfo: str = "", **kwargs: Any) -> None:
        seen.append((conninfo, kwargs))
        raise psycopg.OperationalError("no server in this test")

    monkeypatch.setattr(psycopg.Connection, "connect", classmethod(connect))
    monkeypatch.setattr(ConnectionPool, "open", lambda *args, **kwargs: None)
    credentials = FakeCredentials()
    provider = CloudSqlIamCredentialsProvider("calc-user", credentials, request=object())
    pool = postgres_repository.create_pool(
        "db.internal", 5432, "calculator", "/app/ca.pem", provider
    )

    for _ in range(2):
        with pytest.raises(psycopg.OperationalError):
            pool.connection_class.connect()
        credentials.valid = False

    assert [kwargs["password"] for _, kwargs in seen] == ["access-1", "access-2"]
    assert "sslmode=verify-full" in seen[0][0]
    assert "host=db.internal" in seen[0][0]
