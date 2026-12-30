"""Cloud SQL IAM sign-in: the database user is the service account, its password a token.

The pool asks for credentials when it opens a connection; a token lasts about one hour and is
renewed when it is about to expire or when the database refuses it. Open connections stay.
"""

import functools
import threading
from typing import Any

import google.auth
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request

from calculator_core.application.errors import InfrastructureError
from calculator_core.application.ports.credentials_provider import DatabaseCredentials

# The narrowest scope that signs in to the database.
SQL_LOGIN_SCOPE = "https://www.googleapis.com/auth/sqlservice.login"
TOKEN_TIMEOUT_SECONDS = 5


class CloudSqlIamCredentialsProvider:
    def __init__(self, username: str, credentials: Any, request: Any) -> None:
        self._username = username
        self._credentials = credentials
        self._request = request
        self._lock = threading.Lock()

    def get(self) -> DatabaseCredentials:
        with self._lock:
            if not self._credentials.valid:
                self._renew()
            return DatabaseCredentials(self._username, self._credentials.token)

    def refresh(self) -> DatabaseCredentials:
        with self._lock:
            self._renew()
            return DatabaseCredentials(self._username, self._credentials.token)

    def _renew(self) -> None:
        try:
            self._credentials.refresh(self._request)
        except GoogleAuthError:
            # No chaining: the library message is not ours to show.
            raise InfrastructureError("The database access token could not be obtained.") from None


def default_provider(username: str) -> CloudSqlIamCredentialsProvider:
    """Provider for the identity of the pod."""
    credentials, _ = google.auth.default(scopes=[SQL_LOGIN_SCOPE])
    request = functools.partial(Request(), timeout=TOKEN_TIMEOUT_SECONDS)
    return CloudSqlIamCredentialsProvider(username, credentials, request)
