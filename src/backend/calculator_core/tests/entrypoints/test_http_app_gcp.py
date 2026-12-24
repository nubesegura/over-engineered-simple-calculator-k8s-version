"""The HTTP contract on both providers; on Google every request needs a verified token."""

import io
import json
import logging
from typing import Any

import pytest
from starlette.testclient import TestClient

from calculator_core.application.ports.token_verifier import (
    TokenKeysUnavailableError,
    TokenRejectedError,
)
from calculator_core.application.use_cases.get_history import GetHistory
from calculator_core.application.use_cases.perform_calculation import PerformCalculation
from calculator_core.config.http_service import build_service_app
from calculator_core.config.observability import JsonFormatter
from calculator_core.config.settings import load_settings
from calculator_core.config.wiring import Container
from calculator_core.domain.history import CursorCodec
from tests.entrypoints.test_http_app import RecordingNotifier, SequentialIds
from tests.fakes import CURSOR_KEY, FixedClock, InMemoryCalculationRepository
from tests.unit.test_settings_gcp import AWS, FIRESTORE

GOOD_BEARER = "header-part.payload-part.signature-part"
BEARER = {"Authorization": f"Bearer {GOOD_BEARER}"}
PROVIDERS = {
    "aws": ({**AWS, "CURSOR_KEY_SECRET_ARN": "arn"}, "eks", "/api/eks/v1"),
    "gcp": ({**FIRESTORE, "CURSOR_KEY_SECRET_ID": "cursor"}, "gke", "/api/gke/v1"),
}
TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"


class FakeVerifier:
    def __init__(self) -> None:
        self.seen: list[str] = []
        self.error: Exception | None = None

    def verify(self, token: str) -> str:
        self.seen.append(token)
        if self.error is not None:
            raise self.error
        if token != GOOD_BEARER:
            raise TokenRejectedError("signature")
        return "verified-user"


class Api:
    def __init__(self, provider: str, workload: str = "add") -> None:
        env, self.backend, self.prefix = PROVIDERS[provider]
        self.repository = InMemoryCalculationRepository()
        self.notifier = RecordingNotifier()
        self.verifier = FakeVerifier()
        history = workload == "history"
        container = Container(
            settings=load_settings(workload, env),
            notifier=self.notifier,
            perform_calculation=None
            if history
            else PerformCalculation(self.repository, FixedClock(), SequentialIds()),
            get_history=GetHistory(self.repository, CursorCodec(CURSOR_KEY)) if history else None,
        )
        verifier = self.verifier if provider == "gcp" else None
        self.client = TestClient(
            build_service_app(container, verifier), raise_server_exceptions=False
        )


@pytest.mark.parametrize("provider", ["aws", "gcp"])
def test_the_same_api_answers_on_both_providers(provider: str) -> None:
    api = Api(provider)

    for prefix in ("/api/v1", api.prefix):
        response = api.client.post(f"{prefix}/add", json={"a": 2, "b": 3}, headers=BEARER)
        assert (response.status_code, response.json()["result"]) == (200, "5")
        assert response.json()["backend"] == api.backend
    invalid = api.client.post("/api/v1/add", content=b"nope", headers=BEARER)
    assert (invalid.status_code, invalid.json()["error"]["code"]) == (400, "VALIDATION_ERROR")
    assert api.client.get("/health").json() == {"status": "ok"}
    preflight = api.client.options(f"{api.prefix}/add")
    assert preflight.status_code == 204
    assert preflight.headers["access-control-allow-origin"] == "https://app.example.test"


@pytest.mark.parametrize("provider", ["aws", "gcp"])
def test_the_history_answers_on_both_providers(provider: str) -> None:
    api = Api(provider, "history")

    response = api.client.get(f"{api.prefix}/history", headers=BEARER)

    assert response.json() == {"items": [], "next_cursor": None}


def test_the_aws_prefix_does_not_exist_on_google() -> None:
    api = Api("gcp")

    response = api.client.post("/api/eks/v1/add", json={"a": 1, "b": 1}, headers=BEARER)

    assert response.status_code == 404


@pytest.mark.parametrize(
    "header",
    [
        None,
        "",
        "Bearer",
        "Bearer ",
        f"Basic {GOOD_BEARER}",
        GOOD_BEARER,
        "Bearer forged.token.here",
    ],
)
@pytest.mark.parametrize(
    ("method", "path"),
    [("POST", "/api/v1/add"), ("POST", "/api/gke/v1/add"), ("GET", "/nowhere"), ("OPTIONS", "/no")],
)
def test_without_a_valid_token_nothing_is_calculated_or_stored(
    method: str, path: str, header: str | None
) -> None:
    api = Api("gcp")
    headers = {} if header is None else {"Authorization": header}

    response = api.client.request(method, path, content=b'{"a": 1, "b": 2}', headers=headers)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED"
    assert response.json()["error"]["request_id"]
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.headers["access-control-allow-origin"] == "https://app.example.test"
    assert api.repository.rows == {}
    assert api.notifier.reports == []


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/health/"), ("GET", "//health"), ("OPTIONS", "/api/v1/add/")],
)
def test_only_the_exact_health_and_preflight_paths_skip_the_token(method: str, path: str) -> None:
    api = Api("gcp")

    # A full address: "//health" alone would be read as a host name.
    response = api.client.request(method, f"http://testserver{path}", follow_redirects=False)

    assert response.status_code == 401
    assert api.verifier.seen == []


def test_without_signing_keys_the_answer_is_503_and_the_team_is_alerted() -> None:
    api = Api("gcp")
    api.verifier.error = TokenKeysUnavailableError("The signing keys are not available.")

    response = api.client.post("/api/v1/add", json={"a": 1, "b": 2}, headers=BEARER)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
    assert api.repository.rows == {}
    assert [report.error_type for report in api.notifier.reports] == ["TokenKeysUnavailableError"]


def test_a_failure_of_the_check_itself_never_lets_the_request_through() -> None:
    api = Api("gcp")
    api.verifier.error = RuntimeError("bug")

    response = api.client.post("/api/v1/add", json={"a": 1, "b": 2}, headers=BEARER)

    assert response.status_code == 500
    assert api.repository.rows == {}


def test_google_without_an_injected_verifier_still_checks_the_token() -> None:
    settings = load_settings("add", FIRESTORE)
    repository = InMemoryCalculationRepository()
    container = Container(
        settings,
        RecordingNotifier(),
        PerformCalculation(repository, FixedClock(), SequentialIds()),
        None,
    )
    client = TestClient(build_service_app(container))

    assert client.post("/api/v1/add", json={"a": 1, "b": 2}).status_code == 401
    assert client.post("/api/v1/add", json={"a": 1, "b": 2}, headers=BEARER).status_code == 401


def test_the_request_id_comes_from_a_standard_traceparent() -> None:
    api = Api("gcp")

    response = api.client.get(
        "/nowhere", headers={"traceparent": f"00-{TRACE_ID}-00f067aa0ba902b7-01"}
    )

    assert response.json()["error"]["request_id"] == TRACE_ID


@pytest.mark.parametrize(
    "value",
    [
        "",
        TRACE_ID,
        f"00-{TRACE_ID.upper()}-00f067aa0ba902b7-01",
        f"01-{TRACE_ID}-00f067aa0ba902b7-01",
        f"00-{TRACE_ID}-00f067aa0ba902b7-01-extra",
        f"00-{'0' * 32}-00f067aa0ba902b7-01",
        f"00-{TRACE_ID}-{'0' * 16}-01",
        "00-injected value-00f067aa0ba902b7-01",
    ],
)
def test_a_malformed_traceparent_is_not_used_as_id(value: str) -> None:
    api = Api("gcp")

    response = api.client.get("/nowhere", headers={"traceparent": value})

    request_id = response.json()["error"]["request_id"]
    assert len(request_id) == 32
    assert request_id not in value.lower()


@pytest.mark.parametrize(
    ("provider", "header", "value"),
    [
        ("aws", "traceparent", f"00-{TRACE_ID}-00f067aa0ba902b7-01"),
        ("gcp", "x-amzn-trace-id", f"Root={TRACE_ID}"),
    ],
)
def test_each_provider_ignores_the_trace_header_of_the_other(
    provider: str, header: str, value: str
) -> None:
    response = Api(provider).client.get("/nowhere", headers={header: value, **BEARER})

    assert response.json()["error"]["request_id"] != TRACE_ID


def test_the_log_has_the_verified_user_and_never_the_token() -> None:
    api = Api("gcp")
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter("calculator-add", "dev", severity=True))
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        api.client.post("/api/v1/add", json={"a": 1, "b": 2}, headers=BEARER)
        api.client.post(
            "/api/v1/add", json={"a": 1, "b": 2}, headers={"Authorization": "Bearer un.verified.x"}
        )
        api.verifier.error = TokenKeysUnavailableError("The signing keys are not available.")
        api.client.post("/api/v1/add", json={"a": 1, "b": 2}, headers=BEARER)
    finally:
        root.removeHandler(handler)
        root.setLevel(level)

    output = stream.getvalue()
    entries: list[dict[str, Any]] = [json.loads(line) for line in output.splitlines()]
    assert {"severity", "level"} <= set(entries[0])
    assert any(entry.get("sub") == "verified-user" for entry in entries)
    for secret in (*GOOD_BEARER.split("."), "un.verified.x"):
        assert secret not in output
