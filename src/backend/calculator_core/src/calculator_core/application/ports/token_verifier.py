from typing import Protocol

from calculator_core.application.errors import InfrastructureError
from calculator_core.domain.errors import CalculatorError


class TokenRejectedError(CalculatorError):
    """The bearer token is not acceptable. Translated to 401; the message never holds the token."""

    code = "UNAUTHORIZED"


class TokenKeysUnavailableError(InfrastructureError):
    """No valid copy of the signing keys. Translated to 503 and notified."""

    code = "SERVICE_UNAVAILABLE"


class TokenVerifier(Protocol):
    def verify(self, token: str) -> str:
        """Return the subject of a token that passes every check.

        Raises `TokenRejectedError` or `TokenKeysUnavailableError`; blocks while reading keys.
        """
