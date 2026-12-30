"""Firestore implementation of the calculation repository (one collection, no own index).

The document id is the calculation id, so creating it with "must not exist" makes a second
save a no-op. Decimals are stored as text: they stay exact and keep their trailing zeros. The
order (`occurred_at`, then the document name, both descending) uses the automatic index.
"""

import logging
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from google.api_core import exceptions
from google.auth.exceptions import GoogleAuthError
from google.cloud import firestore
from google.cloud.firestore_v1.bulk_batch import BulkWriteBatch

from calculator_core.application.errors import InfrastructureError
from calculator_core.domain.calculation import Calculation
from calculator_core.domain.history import HistoryCursor
from calculator_core.domain.operation import Operation

logger = logging.getLogger(__name__)

COLLECTION = "calculations"
BATCH_SIZE = 500
# A request waits for a single save; only the ingestion worker can wait longer.
_REQUEST_RETRIES = 3
_BATCH_RETRIES = 8
_BACKOFF_SECONDS = 0.05
_MAX_BACKOFF_SECONDS = 5.0
_REQUEST_TIMEOUT_SECONDS = 5.0
_BATCH_TIMEOUT_SECONDS = 30.0
# Status of one write of a batch (gRPC codes).
_STORED, _ALREADY_EXISTS = 0, 6
# Deadline exceeded, resource exhausted, aborted, internal, unavailable.
_TEMPORARY_CODES = {4, 8, 10, 13, 14}
_TEMPORARY = (
    exceptions.Aborted,
    exceptions.DeadlineExceeded,
    exceptions.InternalServerError,
    exceptions.ResourceExhausted,
    exceptions.ServiceUnavailable,
)
_FAILURES = (exceptions.GoogleAPIError, GoogleAuthError)
_NOT_SAVED = "The calculations could not be saved."


class FirestoreCalculationRepository:
    def __init__(
        self,
        client: firestore.Client,
        collection: str = COLLECTION,
        batch_size: int = BATCH_SIZE,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._client = client
        self._collection = client.collection(collection)
        self._batch_size = batch_size
        self._sleep = sleep

    def save(self, calculation: Calculation) -> bool:
        reference = self._collection.document(str(calculation.id))

        def create() -> bool:
            try:
                reference.create(
                    _to_document(calculation), retry=None, timeout=_REQUEST_TIMEOUT_SECONDS
                )
            except exceptions.AlreadyExists:
                return False
            return True

        return self._request(create, "The calculation could not be saved.")

    def save_many(self, calculations: Sequence[Calculation]) -> int:
        unique: dict[UUID, Calculation] = {}
        for calculation in calculations:
            unique.setdefault(calculation.id, calculation)
        rows = list(unique.values())
        return sum(
            self._write(rows[start : start + self._batch_size])
            for start in range(0, len(rows), self._batch_size)
        )

    def _write(self, rows: list[Calculation]) -> int:
        """Store one group and return how many rows were new; each write has its own status."""
        created = 0
        # Ends: each turn returns, raises or spends a retry.
        for retry in range(_BATCH_RETRIES + 1):
            batch = BulkWriteBatch(self._client)
            for row in rows:
                batch.create(self._collection.document(str(row.id)), _to_document(row))
            try:
                statuses = batch.commit(retry=None, timeout=_BATCH_TIMEOUT_SECONDS).status
            except _TEMPORARY as error:
                failure = type(error).__name__
            except _FAILURES as error:
                raise InfrastructureError(_NOT_SAVED, error) from error
            else:
                codes = [status.code for status in statuses]
                created += codes.count(_STORED)
                refused = set(codes) - {_STORED, _ALREADY_EXISTS} - _TEMPORARY_CODES
                if refused or len(codes) != len(rows):
                    logger.error("Writes refused with status codes %s.", sorted(refused))
                    raise InfrastructureError(_NOT_SAVED)
                rows = [
                    row for row, code in zip(rows, codes, strict=True) if code in _TEMPORARY_CODES
                ]
                if not rows:
                    return created
                failure = "temporary write status"
            if retry < _BATCH_RETRIES:
                self._wait(failure, retry + 1, _BATCH_RETRIES)
        raise InfrastructureError(_NOT_SAVED)

    def list_page(self, limit: int, after: HistoryCursor | None) -> list[Calculation]:
        query: Any = self._collection.order_by(
            "occurred_at", direction=firestore.Query.DESCENDING
        ).order_by("__name__", direction=firestore.Query.DESCENDING)
        if after is not None:
            query = query.start_after(
                {"occurred_at": after.occurred_at, "__name__": str(after.calculation_id)}
            )
        query = query.limit(limit)

        def read() -> list[Calculation]:
            stream = query.stream(retry=None, timeout=_REQUEST_TIMEOUT_SECONDS)
            return [_to_calculation(snapshot.id, snapshot.to_dict()) for snapshot in stream]

        try:
            return self._request(read, "The history could not be read.")
        except (KeyError, TypeError, ValueError, ArithmeticError) as error:
            raise InfrastructureError("The history could not be read.", error) from error

    def _request[T](self, call: Callable[[], T], message: str) -> T:
        retry = 0
        while True:
            try:
                return call()
            except _TEMPORARY as error:
                if retry == _REQUEST_RETRIES:
                    raise InfrastructureError(message, error) from error
                retry += 1
                self._wait(type(error).__name__, retry, _REQUEST_RETRIES)
            except _FAILURES as error:
                raise InfrastructureError(message, error) from error

    def _wait(self, failure: str, retry: int, retries: int) -> None:
        logger.warning("Store not available (%s); retry %d of %d.", failure, retry, retries)
        self._sleep(min(_BACKOFF_SECONDS * 2 ** (retry - 1), _MAX_BACKOFF_SECONDS))


def _to_document(calculation: Calculation) -> dict[str, Any]:
    document: dict[str, Any] = {
        "occurred_at": calculation.occurred_at.astimezone(UTC),
        "operation": calculation.operation.value,
        "operand_a": _decimal_text(calculation.operand_a),
        "operand_b": _decimal_text(calculation.operand_b),
        "result": _decimal_text(calculation.result),
    }
    if calculation.correlation_id is not None:
        document["correlation_id"] = calculation.correlation_id
    return document


def _decimal_text(value: Decimal) -> str:
    # Negative zero is stored as zero, as PostgreSQL does.
    return format(value.copy_abs() if value.is_zero() else value, "f")


def _to_calculation(document_id: str, document: dict[str, Any]) -> Calculation:
    at: datetime = document["occurred_at"].astimezone(UTC)
    return Calculation(
        id=UUID(document_id),
        operation=Operation(document["operation"]),
        operand_a=Decimal(document["operand_a"]),
        operand_b=Decimal(document["operand_b"]),
        result=Decimal(document["result"]),
        # The library returns a subclass with nanoseconds; the domain keeps a plain datetime.
        occurred_at=datetime(
            at.year, at.month, at.day, at.hour, at.minute, at.second, at.microsecond, tzinfo=UTC
        ),
        correlation_id=document.get("correlation_id"),
    )
