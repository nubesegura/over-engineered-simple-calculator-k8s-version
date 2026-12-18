"""Tests of scripts/smoke_jwt.py with a faked transport (no network)."""

from __future__ import annotations

import http.server
import io
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

import pytest
import smoke_jwt

PROBE = "aaa.bbb.ccc-marker-not-printed"
URL = "https://entrance.example.test"


class Fake:
    """Answers per kind of request (with or without token); a list is consumed one answer per attempt."""

    def __init__(self, without: list[int | None], with_token: list[int | None]) -> None:
        self.without = list(without)
        self.with_token = list(with_token)
        self.calls: list[tuple[str, str | None]] = []

    def __call__(self, url: str, token: str | None, timeout: float) -> int | None:
        self.calls.append((url, token))
        queue = self.with_token if token else self.without
        return queue.pop(0) if len(queue) > 1 else queue[0]


def _run(fake: Callable[[str, str | None, float], int | None], retries: int = 3) -> tuple[int, str, list[float]]:
    out = io.StringIO()
    sleeps: list[float] = []
    code = smoke_jwt.run(
        URL + "/",
        "/api/v1/history",
        PROBE,
        retries=retries,
        wait=5,
        timeout=2,
        out=out,
        fetcher=fake,
        sleep=sleeps.append,
    )
    return code, out.getvalue(), sleeps


def test_both_expectations_hold() -> None:
    fake = Fake([401], [200])
    code, text, _ = _run(fake)
    assert code == 0
    assert text.count("PASS") == 2 and "FAIL" not in text
    assert fake.calls == [(URL + "/api/v1/history", None), (URL + "/api/v1/history", PROBE)]


def test_request_without_token_reaching_the_application_fails() -> None:
    code, text, _ = _run(Fake([200], [200]))
    assert code == 1
    assert "FAIL  without a token" in text and "expected 401" in text and "got status 200" in text


def test_valid_token_refused_fails() -> None:
    code, text, _ = _run(Fake([401], [401]))
    assert code == 1
    assert "FAIL  with a valid token" in text and "expected 200" in text and "PASS  without a token" in text


def test_both_failures_are_reported() -> None:
    code, text, _ = _run(Fake([200], [401]))
    assert code == 1 and text.count("FAIL") == 2


def test_retries_while_targets_register_then_passes() -> None:
    code, text, sleeps = _run(Fake([503, None, 401], [502, 200]))
    assert code == 0 and "FAIL" not in text
    assert sleeps == [5, 5, 5]


def test_retries_are_bounded_and_no_answer_is_reported() -> None:
    fake = Fake([None], [503])
    code, text, sleeps = _run(fake, retries=3)
    assert code == 1
    assert len(fake.calls) == 6 and len(sleeps) == 4
    assert "got no answer" in text and "got status 503" in text


def test_a_final_answer_is_not_retried() -> None:
    fake = Fake([403], [200])
    code, _, sleeps = _run(fake)
    assert code == 1 and sleeps == []


def test_token_is_never_printed() -> None:
    _, text, _ = _run(Fake([200], [401]))
    assert PROBE not in text


class _Response:
    status = 200

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


class _Opener:
    def __init__(self, result: Any) -> None:
        self.result = result
        self.requests: list[Any] = []

    def open(self, request: Any, timeout: float) -> Any:
        self.requests.append((request, timeout))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _patch_opener(monkeypatch: pytest.MonkeyPatch, result: Any) -> _Opener:
    opener = _Opener(result)
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_a: opener)
    return opener


def test_fetch_sends_the_bearer_header_only_with_a_token(monkeypatch: pytest.MonkeyPatch) -> None:
    opener = _patch_opener(monkeypatch, _Response())
    assert smoke_jwt.fetch(URL, PROBE, 3) == 200
    assert smoke_jwt.fetch(URL, None, 3) == 200
    with_token, without = (r[0] for r in opener.requests)
    assert with_token.get_header("Authorization") == f"Bearer {PROBE}"
    assert without.get_header("Authorization") is None
    assert opener.requests[0][1] == 3


def test_fetch_maps_http_errors_and_connection_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_opener(monkeypatch, urllib.error.HTTPError(URL, 401, "Unauthorized", {}, None))  # type: ignore[arg-type]
    assert smoke_jwt.fetch(URL, None, 3) == 401
    _patch_opener(monkeypatch, urllib.error.URLError("refused"))
    assert smoke_jwt.fetch(URL, None, 3) is None
    _patch_opener(monkeypatch, TimeoutError())
    assert smoke_jwt.fetch(URL, None, 3) is None


def test_fetch_closes_the_http_error_response(monkeypatch: pytest.MonkeyPatch) -> None:
    body = io.BytesIO(b"denied")
    _patch_opener(monkeypatch, urllib.error.HTTPError(URL, 401, "Unauthorized", {}, body))  # type: ignore[arg-type]
    assert smoke_jwt.fetch(URL, None, 3) == 401
    assert body.closed


def test_a_redirect_is_reported_and_never_followed() -> None:
    paths: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            paths.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.end_headers()

        def log_message(self, *_args: object) -> None:
            return None

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/start"
        assert smoke_jwt.fetch(url, PROBE, 3) == 302
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert paths == ["/start"]


def test_main_requires_https_and_a_token(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv("SMOKE_BASE_URL", raising=False)
    monkeypatch.delenv("SMOKE_ID_TOKEN", raising=False)
    assert smoke_jwt.main([]) == 2
    assert smoke_jwt.main(["--base-url", "http://entrance.example.test"]) == 2
    assert smoke_jwt.main(["--base-url", URL]) == 2
    assert "SMOKE_ID_TOKEN" in capsys.readouterr().err
    monkeypatch.setenv("SMOKE_ID_TOKEN", PROBE)
    assert smoke_jwt.main(["--base-url", URL, "--path", "api"]) == 2
    assert smoke_jwt.main(["--base-url", URL, "--retries", "0"]) == 2
    assert PROBE not in capsys.readouterr().err


def test_main_reads_url_and_token_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SMOKE_BASE_URL", URL)
    monkeypatch.setenv("SMOKE_ID_TOKEN", PROBE)
    fake = Fake([401], [200])
    monkeypatch.setattr(smoke_jwt, "fetch", fake)
    assert smoke_jwt.main(["--retries", "1"]) == 0
    assert fake.calls == [(URL + "/api/v1/history", None), (URL + "/api/v1/history", PROBE)]


@pytest.mark.parametrize(
    "token",
    ["secret-marker\nsecond-line", "secret-marker", "a.b", "a.b.c.d", "a..c", "a b.c.d", "sécret.b.c", "a.b.c=\r"],
)
def test_a_malformed_token_is_rejected_without_echoing_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], token: str
) -> None:
    monkeypatch.setenv("SMOKE_ID_TOKEN", token)
    monkeypatch.setattr(smoke_jwt, "fetch", Fake([401], [200]))
    assert smoke_jwt.main(["--base-url", URL]) == 2
    captured = capsys.readouterr()
    assert "secret-marker" not in captured.out + captured.err
    assert "sécret" not in captured.out + captured.err
    assert "SMOKE_ID_TOKEN" in captured.err
