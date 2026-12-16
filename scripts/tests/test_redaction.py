"""Tests of scripts/redaction.py (task I4.1): account ids, ARNs and repository URLs never reach printed state."""

from __future__ import annotations

import io
import subprocess
import sys
from pathlib import Path

import pytest
import redaction

ACCOUNT = "123456789012"
SCRIPT = Path(redaction.__file__)


def test_a_bare_twelve_digit_id_is_replaced() -> None:
    assert redaction.redact(f"account {ACCOUNT} failed") == f"account {redaction.ACCOUNT_MARKER} failed"


@pytest.mark.parametrize(
    ("arn", "expected"),
    [
        (
            f"arn:aws:secretsmanager:us-east-2:{ACCOUNT}:secret:app-AbCdEf",
            "arn:aws:secretsmanager:us-east-2:<account>:secret:<name>",
        ),
        (f"arn:aws:iam::{ACCOUNT}:role/service-role/some-role", "arn:aws:iam::<account>:role/<name>"),
        (f"arn:aws:sns:us-east-2:{ACCOUNT}:alerts", "arn:aws:sns:us-east-2:<account>:<name>"),
        (f"arn:aws:eks:us-east-2:{ACCOUNT}:cluster/eksc-x-dev", "arn:aws:eks:us-east-2:<account>:cluster/<name>"),
        (f"arn:aws:acm:us-east-2:{ACCOUNT}:certificate/abc-123", "arn:aws:acm:us-east-2:<account>:certificate/<name>"),
        ("arn:aws:s3:::example-bucket/some/key", "arn:aws:s3:::<name>"),
        (
            f"arn:aws:wafv2:us-east-2:{ACCOUNT}:regional/webacl/example/0000",
            "arn:aws:wafv2:us-east-2:<account>:regional/<name>",
        ),
    ],
)
def test_arns_keep_service_and_type_and_lose_account_and_name(arn: str, expected: str) -> None:
    assert redaction.redact(f"state: {arn}, reason: denied") == f"state: {expected}, reason: denied"


def test_an_arn_in_quotes_or_json_stops_at_the_delimiter() -> None:
    text = f'{{"RoleArn": "arn:aws:iam::{ACCOUNT}:role/x"}}'
    assert redaction.redact(text) == '{"RoleArn": "arn:aws:iam::<account>:role/<name>"}'


def test_repository_urls_are_replaced() -> None:
    url = f"https://codeconnections.us-east-2.amazonaws.com/git-http/{ACCOUNT}/us-east-2/abc-def/owner/repo.git"
    out = redaction.redact(f"repository {url}: not found")
    assert out == f"repository {redaction.URL_MARKER}: not found"


def test_urls_with_account_ids_outside_repositories_lose_the_id() -> None:
    out = redaction.redact(f"https://sqs.us-east-2.amazonaws.com/{ACCOUNT}/queue")
    assert ACCOUNT not in out
    assert out.endswith("/queue")


def test_multi_line_input_is_redacted_line_by_line() -> None:
    text = f"one {ACCOUNT}\ntwo arn:aws:sns:us-east-2:{ACCOUNT}:t\nthree clean\n"
    out = redaction.redact(text)
    assert ACCOUNT not in out
    assert out.splitlines()[2] == "three clean"
    assert out.endswith("\n")


def test_eleven_and_thirteen_digit_numbers_are_kept() -> None:
    text = "12345678901 and 1234567890123"
    assert redaction.redact(text) == text


def test_digests_and_hex_runs_are_kept() -> None:
    digest = "sha256:" + "a" * 20 + ACCOUNT + "b" * 32
    commit = "0" * 8 + ACCOUNT + "f" * 20
    assert redaction.redact(f"{digest} {commit}") == f"{digest} {commit}"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"role{ACCOUNT}", "role<account>"),
        (f"acct{ACCOUNT}x", "acct<account>x"),
        (f"%2F{ACCOUNT}%2F", "%2F<account>%2F"),
        (f"arn:aws-cn:iam::{ACCOUNT}:role/x", "arn:aws-cn:iam::<account>:role/<name>"),
    ],
)
def test_an_id_next_to_letters_or_url_encoded_is_replaced(text: str, expected: str) -> None:
    assert redaction.redact(text) == expected


def test_a_digest_and_a_commit_with_an_exact_twelve_digit_stretch_are_protected() -> None:
    digest = "sha256:" + "a" * 20 + ACCOUNT + "b" * 32
    commit = "a" * 14 + ACCOUNT + "b" * 14
    assert len(commit) == 40
    assert redaction.redact(f"{digest} {commit}") == f"{digest} {commit}"
    assert redaction.redact(f"{commit} {ACCOUNT}") == f"{commit} <account>"


def test_the_command_filters_stdin_to_stdout() -> None:
    result = subprocess.run(  # noqa: S603 - fixed interpreter and script path
        [sys.executable, str(SCRIPT)],
        input=f"arn:aws:iam::{ACCOUNT}:role/x\n",
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout == "arn:aws:iam::<account>:role/<name>\n"


def test_main_filters_the_standard_input_in_process(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"role arn:aws:iam::{ACCOUNT}:role/x\nplain\n"))
    assert redaction.main() == 0
    assert capsys.readouterr().out == "role arn:aws:iam::<account>:role/<name>\nplain\n"
