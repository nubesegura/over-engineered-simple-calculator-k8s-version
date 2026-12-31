"""The check of the entrance, with simulated answers."""

from __future__ import annotations

import io
import json
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
import smoke
import smoke_jwt

DOCUMENT = {"context": "oecalc", "hostname": "api-gke.example.invalid", "ipAddress": "192.0.2.10"}
TOKEN = "a.b.c"


class Entrance:
    """Answers like the calculator; the uploaded file reaches the history after one question."""

    def __init__(self) -> None:
        self.items: list[dict[str, str]] = []
        self.without_token = [404, 503, 401]
        self.wrong: dict[str, Any] = {}
        self.uploads: list[str] = []

    def fetch(self, url: str, token: str | None, timeout: float) -> int:
        assert url == "https://api-gke.example.invalid/api/v1/history"
        if token:
            return 200
        return self.without_token.pop(0) if len(self.without_token) > 1 else self.without_token[0]

    def call(self, url: str, token: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        operation = url.rsplit("/", 1)[1]
        if operation == "history":
            return 200, {"items": self.items}
        return 200, {"result": self.wrong.get(operation, str(smoke.OPERATIONS[operation]))}

    def gcloud(self, *args: str) -> str:
        assert args[:2] == ("storage", "cp")
        header, row = Path(args[2]).read_text(encoding="utf-8").splitlines()
        assert header == "operation,operand_a,operand_b,occurred_at"
        self.uploads.append(args[3])
        self.items.append({"operation": "add", "occurred_at": row.split(",")[3].replace("Z", "+00:00")})
        return ""


@pytest.fixture
def entrance(monkeypatch: pytest.MonkeyPatch) -> Entrance:
    fake = Entrance()
    monkeypatch.setattr(smoke, "read_document", lambda *_: DOCUMENT)
    monkeypatch.setattr(smoke, "call", fake.call)
    monkeypatch.setattr(smoke, "gcloud", fake.gcloud)
    monkeypatch.setattr(smoke_jwt, "fetch", fake.fetch)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    monkeypatch.setenv("SMOKE_ID_TOKEN", TOKEN)
    return fake


def run() -> int:
    return smoke.main(["check", "--bucket", "contracts", "--files", "example-files"])


def test_everything_is_checked_after_the_route_appears(entrance: Entrance, capsys: pytest.CaptureFixture[str]) -> None:
    assert run() == 0
    output = capsys.readouterr().out
    assert output.count("PASS") == 7 and "FAIL" not in output
    assert "::warning::the answers do not prove which release gave them" in output
    assert not any(value in output for value in (TOKEN, DOCUMENT["hostname"], DOCUMENT["ipAddress"]))
    assert entrance.uploads[0].startswith("gs://example-files/incoming/smoke-")


def test_without_a_token_the_rest_is_reported_as_not_proven(
    entrance: Entrance, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("SMOKE_ID_TOKEN")
    assert run() == 0
    output = capsys.readouterr().out
    assert "NOT proven" in output and "which release" in output
    entrance.without_token = [200]
    assert run() == 1
    assert "which release" not in capsys.readouterr().out


def test_a_wrong_answer_fails(entrance: Entrance, monkeypatch: pytest.MonkeyPatch) -> None:
    entrance.wrong = {"div": "3"}
    assert run() == 1
    entrance.wrong = {}
    monkeypatch.setattr(smoke, "gcloud", lambda *_: "")  # the file never arrives
    entrance.items = []
    assert run() == 1


def test_a_refused_token_fails(entrance: Entrance, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(smoke_jwt, "fetch", lambda *_: 401)
    assert run() == 1
    assert entrance.uploads == []


@pytest.mark.parametrize("document", [{}, {"hostname": "h"}, {"hostname": "", "ipAddress": "192.0.2.10"}])
def test_an_incomplete_document_stops(monkeypatch: pytest.MonkeyPatch, document: dict[str, str]) -> None:
    monkeypatch.setattr(smoke, "read_document", lambda *_: document)
    assert smoke.main(["gone", "--bucket", "contracts"]) == 1


# Answers of curl over HTTPS, as (exit status, HTTP code)
NO_ROUTE = (0, "404")
NO_CERTIFICATE = (35, "000")  # the address answers TCP and refuses the TLS handshake
NO_NETWORK = (7, "000")


@pytest.mark.parametrize(
    ("answers", "plain", "code"),
    [
        ([(0, "200"), NO_ROUTE, (0, "503"), NO_ROUTE, NO_ROUTE, NO_ROUTE], "301", 0),
        ([NO_ROUTE, NO_ROUTE, (0, "401")], "301", 1),  # a single good answer of a pod is enough to go on waiting
        ([NO_CERTIFICATE], "301", 0),
        ([NO_CERTIFICATE], "000", 1),  # nothing answers on port 80 either: a failure of the network, not a proof
        ([NO_CERTIFICATE], "200", 1),  # not the redirect of the entrance
        ([NO_ROUTE, NO_ROUTE, NO_ROUTE, (0, "401")], "301", 0),
        ([NO_CERTIFICATE] * 20 + [(0, "401")], "301", 0),
        ([NO_CERTIFICATE] * 19 + [(0, "401")], "301", 1),  # it may be a fault, or the release is not off yet
        ([NO_CERTIFICATE] * 19 + [NO_NETWORK] + [NO_CERTIFICATE] * 19 + [(0, "401")], "301", 1),  # the count restarts
        ([NO_CERTIFICATE] * 19 + [NO_ROUTE] * 2 + [(0, "401")], "301", 1),  # the two proofs do not add up
        ([NO_NETWORK], "301", 1),  # no connection proves nothing
        ([(28, "000")], "301", 1),  # nor a timeout
        ([(60, "000")], "301", 1),  # a certificate is served, so the entrance may work for other clients
    ],
)
def test_the_removal_waits_for_the_entrance(
    entrance: Entrance,
    monkeypatch: pytest.MonkeyPatch,
    answers: list[tuple[int, str]],
    plain: str,
    code: int,
) -> None:
    def curl(command: list[str], **_: Any) -> Any:
        if command[-1].startswith("http://"):
            assert "api-gke.example.invalid:80:192.0.2.10" in command
            status, value = 0 if plain != "000" else 7, plain
        else:
            assert "api-gke.example.invalid:443:192.0.2.10" in command
            status, value = answers.pop(0) if len(answers) > 1 else answers[0]
        return type("Done", (), {"returncode": status, "stdout": value})()

    monkeypatch.setattr(subprocess, "run", curl)
    assert smoke.main(["gone", "--bucket", "contracts"]) == code


def test_a_request_sends_the_token_and_reads_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    class Response(io.BytesIO):
        status = 200

    class Opener:
        answer: Any = Response(json.dumps({"result": "1"}).encode())

        def open(self, request: Any, timeout: int) -> Any:
            assert request.get_header("Authorization") == f"Bearer {TOKEN}"
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer

    opener = Opener()
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_: opener)
    assert smoke.call("https://example.invalid", TOKEN, {"a": 1}) == (200, {"result": "1"})
    opener.answer = urllib.error.HTTPError("u", 401, "m", None, None)  # type: ignore[arg-type]
    assert smoke.call("https://example.invalid", TOKEN) == (401, None)
    opener.answer = OSError()
    assert smoke.call("https://example.invalid", TOKEN) == (0, None)
