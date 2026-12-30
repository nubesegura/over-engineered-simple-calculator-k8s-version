"""Objects of one Cloud Storage bucket."""

import logging
from typing import Any

from google.api_core import exceptions
from google.cloud.storage.retry import DEFAULT_RETRY

from calculator_core.application.errors import InfrastructureError

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 30.0


class GcsObjectStore:
    """Every failure other than a missing object on read is an InfrastructureError.

    The catches are broad on purpose: the client raises its own, HTTP and sign-in errors.
    """

    def __init__(self, bucket: Any) -> None:
        self._bucket = bucket

    def read(self, key: str, max_bytes: int) -> bytes | None:
        try:
            # The stored bytes: a decompressed download would ignore the range and be unbounded.
            body: bytes = self._bucket.blob(key).download_as_bytes(
                start=0, end=max_bytes, raw_download=True, timeout=TIMEOUT_SECONDS
            )
        except exceptions.NotFound:
            return None
        except exceptions.RequestRangeNotSatisfiable:
            return b""  # an empty object has no byte range
        except Exception as error:
            raise self._failure("read", error) from error
        return body

    def put(self, key: str, body: bytes) -> None:
        try:
            self._bucket.blob(key).upload_from_string(
                body, content_type="text/plain", retry=DEFAULT_RETRY, timeout=TIMEOUT_SECONDS
            )
        except Exception as error:
            raise self._failure("write", error) from error

    def move(self, source: str, target: str) -> None:
        try:
            blob = self._bucket.blob(source)
            self._bucket.copy_blob(
                blob, self._bucket, target, retry=DEFAULT_RETRY, timeout=TIMEOUT_SECONDS
            )
            try:
                blob.delete(retry=DEFAULT_RETRY, timeout=TIMEOUT_SECONDS)
            except exceptions.NotFound:
                logger.info("The source object was already deleted.")
        except Exception as error:
            raise self._failure("move", error) from error

    @staticmethod
    def _failure(action: str, error: Exception) -> InfrastructureError:
        logger.error("Could not %s an object (%s).", action, type(error).__name__)
        return InfrastructureError(f"The object store could not {action} the file.", error)
