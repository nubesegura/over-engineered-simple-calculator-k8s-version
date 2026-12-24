"""Token rules of the Google deployment, with keys made here: no network and no AWS credential."""

import base64
import hashlib
import hmac
import io
import json
import logging
import threading
import time
import urllib.request
from collections.abc import Iterator
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from calculator_core.adapters.outbound import cognito_token_verifier as module
from calculator_core.adapters.outbound.cognito_token_verifier import CognitoTokenVerifier
from calculator_core.application.ports.token_verifier import (
    TokenKeysUnavailableError,
    TokenRejectedError,
)

ISSUER = "https://cognito-idp.us-east-2.amazonaws.com/us-east-2_ExamplePool"
CLIENT_ID = "exampleclientid"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
MINUTE, HOUR = 60.0, 3600.0


def jwk(key: rsa.RSAPrivateKey, kid: str, **extra: str) -> dict[str, Any]:
    data: dict[str, Any] = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    return {**data, "kid": kid, "alg": "RS256", "use": "sig", **extra}


class KeyService:
    """Stands for the key endpoint of the user pool, with a clock that the test moves."""

    def __init__(self, *keys: dict[str, Any]) -> None:
        self.keys = list(keys) or [jwk(KEY, "key-1")]
        self.down = False
        self.body: bytes | None = None
        self.urls: list[str] = []
        self.now = 1000.0

    def fetch(self, url: str) -> bytes:
        self.urls.append(url)
        if self.down:
            raise OSError("unreachable")
        return self.body if self.body is not None else json.dumps({"keys": self.keys}).encode()

    def verifier(self) -> CognitoTokenVerifier:
        return CognitoTokenVerifier(ISSUER, CLIENT_ID, fetch=self.fetch, monotonic=lambda: self.now)


def claims(**changes: Any) -> dict[str, Any]:
    now = int(time.time())
    base = {
        "sub": "user-1",
        "iss": ISSUER,
        "aud": CLIENT_ID,
        "token_use": "id",
        "iat": now,
        "exp": now + 3600,
    }
    return {k: v for k, v in {**base, **changes}.items() if v is not None}


def token(kid: str | None = "key-1", key: rsa.RSAPrivateKey = KEY, **changes: Any) -> str:
    headers = {"kid": kid} if kid is not None else {}
    return jwt.encode(claims(**changes), key, algorithm="RS256", headers=headers)


def segment(data: dict[str, Any] | bytes) -> str:
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def forged(alg: str, secret: bytes | None) -> str:
    signing_input = f"{segment({'alg': alg, 'kid': 'key-1'})}.{segment(claims())}"
    if secret is None:
        return signing_input + "."
    mac = hmac.new(secret, signing_input.encode(), hashlib.sha256).digest()
    return f"{signing_input}.{segment(mac)}"


def test_a_valid_token_gives_its_subject_and_reads_the_pool_keys() -> None:
    service = KeyService()

    assert service.verifier().verify(token()) == "user-1"
    assert service.urls == [ISSUER + "/.well-known/jwks.json"]


def test_an_expiry_within_the_tolerance_is_accepted() -> None:
    assert KeyService().verifier().verify(token(exp=int(time.time()) - 30)) == "user-1"


@pytest.mark.parametrize(
    "changes",
    [
        {"iss": ISSUER + "x"},
        {"iss": "https://cognito-idp.us-east-2.amazonaws.com/us-east-2_OtherPool"},
        {"iss": None},
        {"aud": "another-client"},
        {"aud": [CLIENT_ID, "another-client"]},
        {"aud": None},
        {"token_use": "access"},
        {"token_use": None},
        {"exp": 1},
        {"exp": None},
        {"sub": None},
        {"sub": ""},
        {"sub": 7},
        {"nbf": 4_000_000_000},
    ],
)
def test_a_token_with_a_wrong_or_missing_claim_is_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(TokenRejectedError):
        KeyService().verifier().verify(token(**changes))


def test_a_signature_of_another_key_or_a_changed_payload_is_rejected() -> None:
    verifier = KeyService().verifier()
    header, _, signature = token().split(".")

    for bad in (token(key=OTHER_KEY), f"{header}.{segment(claims(sub='admin'))}.{signature}"):
        with pytest.raises(TokenRejectedError):
            verifier.verify(bad)


def test_algorithm_confusion_is_rejected_without_reading_keys() -> None:
    public_pem = KEY.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    service = KeyService()
    rs512 = jwt.encode(claims(), KEY, algorithm="RS512", headers={"kid": "key-1"})

    for bad in (forged("HS256", public_pem), forged("none", None), forged("NONE", None), rs512):
        with pytest.raises(TokenRejectedError):
            service.verifier().verify(bad)
    assert service.urls == []


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "abc",
        "a.b.c",
        "....",
        "é.é.é",
        "\udcff.a.b",
        f"{segment(b'[1]')}.{segment(b'x')}.x",
        f"{segment(b'[' * 6000)}.a.b",
        f"{segment({'alg': 'RS256', 'kid': 7})}.{segment(claims())}.x",
        f"{segment({'alg': 'RS256', 'kid': 'k' * 500})}.{segment(claims())}.x",
        "x" * 20_000,
    ],
)
def test_hostile_input_is_rejected_without_reading_keys(bad: str) -> None:
    service = KeyService()

    with pytest.raises(TokenRejectedError):
        service.verifier().verify(bad)
    assert service.urls == []


def test_a_token_without_key_id_is_rejected() -> None:
    with pytest.raises(TokenRejectedError):
        KeyService().verifier().verify(token(kid=None))


def test_a_flood_of_unknown_key_ids_reads_the_keys_at_most_once_per_minute() -> None:
    service = KeyService()
    verifier = service.verifier()
    verifier.verify(token())

    for number in range(50):
        with pytest.raises(TokenRejectedError):
            verifier.verify(token(kid=f"unknown-{number}"))
    assert len(service.urls) == 1

    service.now += MINUTE
    for number in range(50):
        with pytest.raises(TokenRejectedError):
            verifier.verify(token(kid=f"unknown-{number}"))
    assert len(service.urls) == 2


def test_an_unknown_key_id_does_not_wait_for_a_read_in_progress() -> None:
    service = KeyService()
    reading, release = threading.Event(), threading.Event()
    block = False

    def fetch(url: str) -> bytes:
        if block:
            reading.set()
            release.wait(5)
        return service.fetch(url)

    verifier = CognitoTokenVerifier(ISSUER, CLIENT_ID, fetch=fetch, monotonic=lambda: service.now)
    verifier.verify(token())
    block = True
    service.now += MINUTE

    def read() -> None:
        with pytest.raises(TokenRejectedError):
            verifier.verify(token(kid="unknown-1"))

    reader = threading.Thread(target=read)
    reader.start()
    assert reading.wait(5)
    started = time.monotonic()

    with pytest.raises(TokenRejectedError):
        verifier.verify(token(kid="unknown-2"))
    waited = time.monotonic() - started
    release.set()
    reader.join(10)

    assert waited < 2
    assert verifier.verify(token()) == "user-1"


def test_a_new_signing_key_is_accepted_after_at_most_one_minute() -> None:
    service = KeyService()
    verifier = service.verifier()
    verifier.verify(token())
    service.keys.append(jwk(OTHER_KEY, "key-2"))

    service.now += MINUTE

    assert verifier.verify(token(kid="key-2", key=OTHER_KEY)) == "user-1"


def test_the_keys_are_cached_for_one_hour_and_then_read_again() -> None:
    service = KeyService()
    verifier = service.verifier()
    verifier.verify(token())

    service.now += HOUR - 1
    verifier.verify(token())
    assert len(service.urls) == 1

    service.now += 1
    service.keys = [jwk(OTHER_KEY, "key-2")]
    with pytest.raises(TokenRejectedError):
        verifier.verify(token())


def test_an_old_copy_serves_up_to_24_hours_while_the_key_service_is_down() -> None:
    service = KeyService()
    verifier = service.verifier()
    verifier.verify(token())
    service.down = True

    service.now += 24 * HOUR - 1
    for _ in range(3):
        assert verifier.verify(token()) == "user-1"
    assert len(service.urls) == 2  # one failed retry, then quiet for a minute
    with pytest.raises(TokenRejectedError):
        verifier.verify(token(kid="unknown"))

    service.now += 1
    with pytest.raises(TokenKeysUnavailableError):
        verifier.verify(token())


def test_without_any_copy_the_service_is_unavailable_until_the_keys_can_be_read() -> None:
    service = KeyService()
    service.down = True
    verifier = service.verifier()

    for _ in range(3):
        with pytest.raises(TokenKeysUnavailableError):
            verifier.verify(token())
    assert len(service.urls) == 1

    service.down = False
    service.now += MINUTE
    assert verifier.verify(token()) == "user-1"


@pytest.mark.parametrize(
    "body",
    [
        b"<html>",
        b"[]",
        b'{"keys": 1}',
        b'{"keys": []}',
        b'{"keys": [1, {"kty": "oct", "kid": "key-1", "k": "c2VjcmV0"}]}',
        json.dumps({"keys": [jwk(KEY, "key-1", use="enc")]}).encode(),
        json.dumps({"keys": [jwk(KEY, "key-1", alg="RS512")]}).encode(),
        b'{"keys": [{"kty": "RSA", "kid": "key-1"}]}',
        b" " * 70_000,
    ],
)
def test_an_unusable_answer_of_the_key_service_keeps_the_old_copy(body: bytes) -> None:
    service = KeyService()
    verifier = service.verifier()
    verifier.verify(token())
    service.body = body
    service.now += HOUR

    assert verifier.verify(token()) == "user-1"

    fresh = service.verifier()
    with pytest.raises(TokenKeysUnavailableError):
        fresh.verify(token())


def test_a_weak_key_is_not_trusted() -> None:
    weak = rsa.generate_private_key(public_exponent=65537, key_size=1024)  # noqa: S505
    service = KeyService(jwk(weak, "key-1"))

    with pytest.warns(jwt.warnings.InsecureKeyLengthWarning):
        signed = token(key=weak)
    with pytest.raises(TokenRejectedError):
        service.verifier().verify(signed)


def test_neither_the_errors_nor_the_log_show_the_token(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    service = KeyService()
    verifier = service.verifier()
    bad_tokens = [
        token(aud="another"),
        token(key=OTHER_KEY),
        token(kid="unknown"),
        "aaaa.bbbb.cccc",
    ]
    messages = []
    for bad in bad_tokens:
        with pytest.raises(TokenRejectedError) as raised:
            verifier.verify(bad)
        assert raised.value.__cause__ is None
        messages.append(str(raised.value))
    service.down = True
    service.now += 25 * HOUR
    with pytest.raises(TokenKeysUnavailableError) as unavailable:
        verifier.verify(token())
    messages.append(str(unavailable.value))

    text = caplog.text + " ".join(messages)
    for bad in bad_tokens:
        for part in bad.split("."):
            assert part not in text


class _Answer(io.BytesIO):
    def __enter__(self) -> _Answer:
        return self


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[str, float]]]:
    calls: list[tuple[str, float]] = []

    def fake_open(url: str, timeout: float) -> _Answer:
        calls.append((url, timeout))
        return _Answer(b"x" * 100_000)

    monkeypatch.setattr(module._OPENER, "open", fake_open)
    yield calls


def test_the_default_read_is_bounded_in_time_and_size(opened: list[tuple[str, float]]) -> None:
    body = module.https_get(ISSUER)

    assert opened == [(ISSUER, module.HTTP_TIMEOUT_SECONDS)]
    assert len(body) == module.MAX_KEYS_BYTES + 1


def test_the_default_read_follows_no_redirect() -> None:
    handler = module._NoRedirect()
    request = urllib.request.Request(ISSUER)

    assert handler.redirect_request(request, None, 302, "Found", {}, "http://example.test") is None
