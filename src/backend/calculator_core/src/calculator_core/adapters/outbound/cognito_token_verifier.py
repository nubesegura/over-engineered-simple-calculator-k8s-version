"""Checks an id token of a Cognito user pool: RS256 signature, issuer, audience, use and expiry.

The signing keys are public. A copy is used for one hour and, if the pool cannot be reached,
for up to 24 hours. They are read at most once per minute, whatever the tokens ask for.
"""

import json
import logging
import threading
import time
import urllib.request
from collections.abc import Callable
from typing import Any

import jwt

from calculator_core.application.ports.token_verifier import (
    TokenKeysUnavailableError,
    TokenRejectedError,
)

logger = logging.getLogger(__name__)

# Fixed here and never taken from the token or the keys.
ALGORITHM = "RS256"
LEEWAY_SECONDS = 60
MAX_TOKEN_CHARS = 8192
MAX_KEY_ID_CHARS = 256
MAX_KEYS_BYTES = 65536
HTTP_TIMEOUT_SECONDS = 3.0
FRESH_SECONDS = 3600.0
STALE_SECONDS = 86400.0
MIN_SECONDS_BETWEEN_READS = 60.0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> urllib.request.Request | None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def https_get(url: str) -> bytes:
    """Read at most one byte more than the limit, so that an oversized answer is noticed."""
    with _OPENER.open(url, timeout=HTTP_TIMEOUT_SECONDS) as response:
        body: bytes = response.read(MAX_KEYS_BYTES + 1)
    return body


class CognitoTokenVerifier:
    def __init__(
        self,
        issuer: str,
        client_id: str,
        fetch: Callable[[str], bytes] = https_get,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if not issuer.startswith("https://") or not client_id:
            raise ValueError("An https issuer and a client id are required.")
        self._issuer = issuer
        self._client_id = client_id
        self._fetch = fetch
        self._monotonic = monotonic
        self._lock = threading.Lock()
        # Replaced as a whole, so readers need no lock: (time of the read, keys by id).
        self._copy: tuple[float, dict[str, jwt.PyJWK]] | None = None
        self._last_read: float | None = None

    def verify(self, token: str) -> str:
        key = self._key(self._key_id(token))
        try:
            claims = jwt.decode(
                token,
                key.key,
                algorithms=[ALGORITHM],
                audience=self._client_id,
                issuer=self._issuer,
                leeway=LEEWAY_SECONDS,
                options={
                    "require": ["exp", "iss", "aud", "sub", "token_use"],
                    "strict_aud": True,
                    "enforce_minimum_key_length": True,
                },
            )
        except (jwt.PyJWTError, ValueError, TypeError, OverflowError, RecursionError) as error:
            # No chaining and no library message: either could echo part of the token.
            raise TokenRejectedError(type(error).__name__) from None
        if claims["token_use"] != "id":  # noqa: S105 - a claim value, not a password
            raise TokenRejectedError("Not an id token.")
        subject = claims["sub"]
        if not isinstance(subject, str) or not subject:
            raise TokenRejectedError("The token has no subject.")
        return subject

    def _key_id(self, token: str) -> str:
        """Refuse other algorithms before any key is read."""
        if len(token) > MAX_TOKEN_CHARS:
            raise TokenRejectedError("The token is too long.")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError, ValueError, TypeError, RecursionError:
            raise TokenRejectedError("The token cannot be read.") from None
        if header.get("alg") != ALGORITHM:
            raise TokenRejectedError("Algorithm not allowed.")
        kid = header.get("kid")
        if not isinstance(kid, str) or not 0 < len(kid) <= MAX_KEY_ID_CHARS:
            raise TokenRejectedError("Missing or invalid key id.")
        return kid

    def _key(self, kid: str) -> jwt.PyJWK:
        key = self._find(kid, FRESH_SECONDS)
        if key is not None:
            return key
        # With a usable copy nobody waits for a read that another request is doing, so that
        # unknown key ids cannot hold the request threads.
        if self._lock.acquire(blocking=not self._has_usable_copy()):
            try:
                if self._find(kid, FRESH_SECONDS) is None:
                    self._read_keys()
            finally:
                self._lock.release()
        key = self._find(kid, STALE_SECONDS)
        if key is not None:
            return key
        if not self._has_usable_copy():
            raise TokenKeysUnavailableError("The signing keys are not available.")
        raise TokenRejectedError("Unknown key id.")

    def _has_usable_copy(self) -> bool:
        return self._copy is not None and self._monotonic() - self._copy[0] < STALE_SECONDS

    def _find(self, kid: str, max_age: float) -> jwt.PyJWK | None:
        copy = self._copy
        if copy is None or self._monotonic() - copy[0] >= max_age:
            return None
        return copy[1].get(kid)

    def _read_keys(self) -> None:
        now = self._monotonic()
        if self._last_read is not None and now - self._last_read < MIN_SECONDS_BETWEEN_READS:
            return
        self._last_read = now
        try:
            keys = _parse_keys(self._fetch(f"{self._issuer}/.well-known/jwks.json"))
        except Exception as error:
            # Any failure keeps the old copy. Type only: the answer is not ours to log.
            logger.error("The signing keys could not be read (%s).", type(error).__name__)
            return
        self._copy = (now, keys)


def _parse_keys(body: bytes) -> dict[str, jwt.PyJWK]:
    if len(body) > MAX_KEYS_BYTES:
        raise ValueError("The key list is too large.")
    document = json.loads(body)
    entries = document.get("keys") if isinstance(document, dict) else None
    if not isinstance(entries, list):
        raise ValueError("The key list has an unexpected format.")
    keys: dict[str, jwt.PyJWK] = {}
    for entry in entries:
        if not (
            isinstance(entry, dict)
            and entry.get("kty") == "RSA"
            and isinstance(entry.get("kid"), str)
            and entry.get("use", "sig") == "sig"
            and entry.get("alg", ALGORITHM) == ALGORITHM
            and "d" not in entry
        ):
            continue
        try:
            keys[entry["kid"]] = jwt.PyJWK(entry, algorithm=ALGORITHM)
        except jwt.PyJWTError, ValueError, TypeError:
            continue
    if not keys:
        raise ValueError("The key list has no usable key.")
    return keys
