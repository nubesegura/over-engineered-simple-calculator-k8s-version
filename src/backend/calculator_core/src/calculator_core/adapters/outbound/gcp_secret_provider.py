"""Reads the history cursor key from Secret Manager, once for the life of the process."""

from typing import Any

from google.api_core.exceptions import GoogleAPIError
from google.auth.exceptions import GoogleAuthError

from calculator_core.adapters.outbound.cursor_key_format import key_from_secret
from calculator_core.application.errors import InfrastructureError

TIMEOUT_SECONDS = 10.0


class GcpSecretCursorKeyProvider:
    """`secret_id` is a secret name or its full path, with or without a version."""

    def __init__(self, project_id: str, secret_id: str, client: Any) -> None:
        name = secret_id
        if not name.startswith("projects/"):
            name = f"projects/{project_id}/secrets/{name}"
        if "/versions/" not in name:
            name = f"{name}/versions/latest"
        self._name = name
        self._client = client
        self._cached: bytes | None = None

    def get(self) -> bytes:
        if self._cached is None:
            self._cached = self._fetch()
        return self._cached

    def _fetch(self) -> bytes:
        try:
            response = self._client.access_secret_version(name=self._name, timeout=TIMEOUT_SECONDS)
        except (GoogleAPIError, GoogleAuthError) as error:
            raise InfrastructureError("The cursor key could not be read.", error) from error
        try:
            key = key_from_secret(response.payload.data.decode("utf-8"))
        except UnicodeDecodeError:
            key = ""  # not chained: the error would hold part of the secret
        if not key:
            raise InfrastructureError("The cursor key secret has an unexpected format.")
        return key.encode()
