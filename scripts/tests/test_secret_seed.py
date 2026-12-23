"""Tests of scripts/secret_seed.py with a faked Secrets Manager client."""

from __future__ import annotations

import json
from typing import Any

import pytest
import secret_seed

ARN = "arn:aws:secretsmanager:us-east-2:111122223333:secret:sm-mock-AbC123"
ARGS = ["--secret-id", "sm-mock", "--key", "password", "--length", "32", "--field", "username=calc_app"]
VALUE = "generated" * 4


class AwsError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(f"{code} {ARN}")
        self.response = {"Error": {"Code": code}}


class Secrets:
    def __init__(self, stages: list[str] | None = None, deleted: bool = False, error: str = "") -> None:
        self.stages = stages
        self.deleted = deleted
        self.error = error
        self.written: list[dict[str, Any]] = []

    def describe_secret(self, SecretId: str) -> dict[str, Any]:  # noqa: N803
        versions = {} if self.stages is None else {"v1": self.stages}
        return {"ARN": ARN, "VersionIdsToStages": versions, **({"DeletedDate": 1} if self.deleted else {})}

    def get_random_password(self, **_: Any) -> dict[str, str]:
        return {"RandomPassword": VALUE}

    def put_secret_value(self, **request: Any) -> None:
        if self.error:
            raise AwsError(self.error)
        self.written.append(request)


def test_a_secret_without_a_value_gets_the_fields_and_a_random_part(capsys: pytest.CaptureFixture[str]) -> None:
    client = Secrets()
    assert secret_seed.main(ARGS, client) == 0
    assert json.loads(client.written[0]["SecretString"]) == {"username": "calc_app", "password": VALUE}
    assert VALUE not in capsys.readouterr().out


def test_a_secret_with_a_current_value_is_never_written() -> None:
    client = Secrets(stages=["AWSCURRENT"])
    assert secret_seed.main(ARGS, client) == 0 and client.written == []


@pytest.mark.parametrize("client", [Secrets(deleted=True), Secrets(error="AccessDeniedException")])
def test_refusals_and_failures_print_no_value_and_no_arn(client: Secrets, capsys: pytest.CaptureFixture[str]) -> None:
    assert secret_seed.main(ARGS, client) == 1
    out = capsys.readouterr().out
    assert "::error::" in out and VALUE not in out and "arn:" not in out and client.written == []


@pytest.mark.parametrize("bad", [["--field", "novalue"], ["--length", "8"]])
def test_bad_arguments_are_refused(bad: list[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        secret_seed.main([*ARGS, *bad], Secrets())
    assert stop.value.code == 2
