"""DynamoDB implementation of the calculation repository (one table, no index).

A row is two items written in one transaction: the history row, whose sort key is
`<UTC time>#<id>` so that key order is the history order, and a marker keyed by the id,
which makes a second save of that id a no-op even with another time. Decimals are stored
as text: DynamoDB numbers hold 38 digits at most and drop trailing zeros.
"""

import logging
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from botocore.exceptions import BotoCoreError, ClientError

from calculator_core.adapters.outbound.aws_errors import describe_error
from calculator_core.application.errors import InfrastructureError
from calculator_core.domain.calculation import Calculation
from calculator_core.domain.history import HistoryCursor
from calculator_core.domain.operation import Operation

logger = logging.getLogger(__name__)

_HISTORY_PARTITION = "HISTORY"
_MARKER_PREFIX = "ID#"
_MARKER_SORT_KEY = "ID"
# A transaction holds 100 items and each row takes two.
_ROWS_PER_TRANSACTION = 50
# The SDK does not retry a canceled transaction, so these are retried here.
_RETRYABLE_REASONS = {"TransactionConflict", "ThrottlingError", "ProvisionedThroughputExceeded"}
_RETRYABLE_ERRORS = {
    "ThrottlingException",
    "ProvisionedThroughputExceededException",
    "RequestLimitExceeded",
    "TransactionInProgressException",
}
# A request waits for a single save; only the ingestion worker can wait longer.
_SAVE_RETRIES = 3
_BATCH_RETRIES = 8
_BACKOFF_SECONDS = 0.05
_MAX_BACKOFF_SECONDS = 5.0


class DynamoDbCalculationRepository:
    def __init__(
        self, client: Any, table_name: str, sleep: Callable[[float], None] = time.sleep
    ) -> None:
        self._client = client
        self._table_name = table_name
        self._sleep = sleep

    def save(self, calculation: Calculation) -> bool:
        return self._write([calculation], _SAVE_RETRIES) == 1

    def save_many(self, calculations: Sequence[Calculation]) -> int:
        unique: dict[UUID, Calculation] = {}
        for calculation in calculations:
            unique.setdefault(calculation.id, calculation)
        rows = list(unique.values())
        return sum(
            self._write(rows[start : start + _ROWS_PER_TRANSACTION], _BATCH_RETRIES)
            for start in range(0, len(rows), _ROWS_PER_TRANSACTION)
        )

    def _write(self, rows: list[Calculation], max_retries: int) -> int:
        """Store a chunk in one transaction and return how many of its rows were new."""
        retries = 0
        # Ends: each turn returns, raises, drops a row or spends a retry.
        while rows:
            try:
                self._client.transact_write_items(TransactItems=self._actions(rows))
                return len(rows)
            except ClientError as error:
                reasons = [
                    reason.get("Code", "None")
                    for reason in error.response.get("CancellationReasons", [])
                ]
                # Two reasons per row, in the order of the actions; the marker is the first.
                stored = {
                    index // 2
                    for index, reason in enumerate(reasons)
                    if reason == "ConditionalCheckFailed"
                }
                if stored:
                    rows = [row for index, row in enumerate(rows) if index not in stored]
                    continue
                if retries == max_retries or not _is_retryable(error, reasons):
                    raise InfrastructureError(
                        "The calculations could not be saved.", error
                    ) from error
                retries += 1
                logger.warning(
                    "Save not accepted (%s); retry %d of %d.",
                    describe_error(error),
                    retries,
                    max_retries,
                )
                self._sleep(min(_BACKOFF_SECONDS * 2 ** (retries - 1), _MAX_BACKOFF_SECONDS))
            except BotoCoreError as error:
                raise InfrastructureError("The calculations could not be saved.", error) from error
        return 0

    def _actions(self, rows: list[Calculation]) -> list[dict[str, Any]]:
        actions: list[dict[str, Any]] = []
        for row in rows:
            marker = {
                "TableName": self._table_name,
                "Item": _marker_item(row.id),
                "ConditionExpression": "attribute_not_exists(pk)",
            }
            history = {"TableName": self._table_name, "Item": _history_item(row)}
            actions += [{"Put": marker}, {"Put": history}]
        return actions

    def list_page(self, limit: int, after: HistoryCursor | None) -> list[Calculation]:
        condition = "pk = :pk"
        values = {":pk": {"S": _HISTORY_PARTITION}}
        if after is not None:
            condition += " AND sk < :sk"
            values[":sk"] = {"S": _sort_key(after.occurred_at, after.calculation_id)}
        request: dict[str, Any] = {
            "TableName": self._table_name,
            "KeyConditionExpression": condition,
            "ExpressionAttributeValues": values,
            "ConsistentRead": True,
            "ScanIndexForward": False,
        }
        rows: list[Calculation] = []
        try:
            while True:
                response = self._client.query(**request, Limit=limit - len(rows))
                rows.extend(_to_calculation(item) for item in response["Items"])
                last_key = response.get("LastEvaluatedKey")
                if last_key is None or len(rows) >= limit:
                    return rows
                request["ExclusiveStartKey"] = last_key
        except (
            ClientError,
            BotoCoreError,
            KeyError,
            ValueError,
            ArithmeticError,  # a decimal that cannot be parsed
        ) as error:
            raise InfrastructureError("The history could not be read.", error) from error


def _is_retryable(error: ClientError, reasons: list[str]) -> bool:
    """A canceled transaction is judged by its reasons; any other failure by its code."""
    failures = set(reasons) - {"None"}
    if failures:
        return failures <= _RETRYABLE_REASONS
    return error.response.get("Error", {}).get("Code") in _RETRYABLE_ERRORS


def _sort_key(occurred_at: datetime, calculation_id: UUID) -> str:
    # Fixed width: without `timespec`, a zero fraction is dropped and the text order breaks.
    instant = occurred_at.astimezone(UTC).isoformat(timespec="microseconds")
    return f"{instant}#{calculation_id}"


def _marker_item(calculation_id: UUID) -> dict[str, Any]:
    return {"pk": {"S": f"{_MARKER_PREFIX}{calculation_id}"}, "sk": {"S": _MARKER_SORT_KEY}}


def _history_item(calculation: Calculation) -> dict[str, Any]:
    item = {
        "pk": {"S": _HISTORY_PARTITION},
        "sk": {"S": _sort_key(calculation.occurred_at, calculation.id)},
        "operation": {"S": calculation.operation.value},
        "operand_a": {"S": _decimal_text(calculation.operand_a)},
        "operand_b": {"S": _decimal_text(calculation.operand_b)},
        "result": {"S": _decimal_text(calculation.result)},
    }
    if calculation.correlation_id is not None:
        item["correlation_id"] = {"S": calculation.correlation_id}
    return item


def _decimal_text(value: Decimal) -> str:
    # Negative zero is stored as zero, as PostgreSQL does.
    return format(value.copy_abs() if value.is_zero() else value, "f")


def _to_calculation(item: dict[str, Any]) -> Calculation:
    occurred_at, calculation_id = item["sk"]["S"].split("#")
    correlation_id = item.get("correlation_id")
    return Calculation(
        id=UUID(calculation_id),
        operation=Operation(item["operation"]["S"]),
        operand_a=Decimal(item["operand_a"]["S"]),
        operand_b=Decimal(item["operand_b"]["S"]),
        result=Decimal(item["result"]["S"]),
        occurred_at=datetime.fromisoformat(occurred_at),
        correlation_id=None if correlation_id is None else correlation_id["S"],
    )
