"""Contract of the calculation repository, run against every store that implements it.

The PostgreSQL cases carry the `postgres` marker and need `TEST_DATABASE_URL` (the CI has a
postgres service; locally, start a throwaway container and export the variable). Without it
they are skipped. DynamoDB is mocked with moto.
"""

import os
from collections.abc import Generator, Iterator
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import boto3
import psycopg
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from moto import mock_aws
from psycopg_pool import ConnectionPool

from calculator_core.adapters.outbound.dynamodb_repository import DynamoDbCalculationRepository
from calculator_core.adapters.outbound.postgres_repository import PostgresCalculationRepository
from calculator_core.application.errors import InfrastructureError
from calculator_core.application.ports.calculation_repository import CalculationRepository
from calculator_core.domain.calculation import Calculation
from calculator_core.domain.history import HistoryCursor, cursor_for
from calculator_core.domain.operation import Operation
from tests.fakes import FIXED_NOW, history_table

DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
TABLE = "history-test"
HOSTILE = "x'); DROP TABLE calculations;--"
# Same table as the migration (kept inline so these tests do not depend on it).
SCHEMA = """
DROP TABLE IF EXISTS calculations;
CREATE TABLE calculations (
    calculation_id uuid PRIMARY KEY,
    operation text NOT NULL CHECK (operation IN ('add', 'sub', 'mul', 'div')),
    operand_a numeric NOT NULL,
    operand_b numeric NOT NULL,
    result numeric NOT NULL,
    occurred_at timestamptz NOT NULL,
    correlation_id text
);
CREATE INDEX calculations_history_idx ON calculations (occurred_at DESC, calculation_id DESC);
"""


def _calculation(seconds: float, number: int, result: str = "3") -> Calculation:
    return Calculation(
        id=UUID(int=number),
        operation=Operation.DIV,
        operand_a=Decimal("1.5"),
        operand_b=Decimal("0.5"),
        result=Decimal(result),
        occurred_at=FIXED_NOW + timedelta(seconds=seconds),
        correlation_id="corr",
    )


def _postgres() -> Iterator[CalculationRepository]:
    if not DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    with psycopg.connect(DATABASE_URL, autocommit=True) as admin:
        admin.execute(SCHEMA)
    with ConnectionPool(DATABASE_URL, min_size=1, max_size=2, open=True) as pool:
        yield PostgresCalculationRepository(pool)


def _dynamodb() -> Generator[CalculationRepository]:
    with mock_aws():
        client = boto3.client(
            "dynamodb",
            region_name="us-east-2",
            aws_access_key_id="testing",
            aws_secret_access_key="testing",  # noqa: S106 - mocked service
        )
        client.create_table(**history_table(TABLE))
        yield DynamoDbCalculationRepository(client, TABLE)


@pytest.fixture(
    params=[pytest.param(_postgres, marks=pytest.mark.postgres), _dynamodb],
    ids=["postgres", "dynamodb"],
)
def repository(request: pytest.FixtureRequest) -> Iterator[CalculationRepository]:
    yield from request.param()


def _pages(repository: CalculationRepository, limit: int) -> list[Calculation]:
    rows: list[Calculation] = []
    after: HistoryCursor | None = None
    for _ in range(20):
        page = repository.list_page(limit, after)
        if not page:
            return rows
        rows.extend(page)
        after = cursor_for(page[-1])
    raise AssertionError("paging did not end")


@pytest.mark.parametrize(
    "value",
    ["3.000000000000000000000000000001", "2.500", "1234567890" * 4 + ".10", "-0.00"],
    ids=["many-decimals", "trailing-zeros", "over-38-digits", "negative-zero"],
)
def test_saved_calculation_is_read_back_unchanged(
    repository: CalculationRepository, value: str
) -> None:
    saved = replace(_calculation(0, 1, value), operand_a=Decimal(value))

    assert repository.save(saved) is True

    [row] = repository.list_page(10, None)
    assert row == saved
    stored = value.removeprefix("-") if Decimal(value).is_zero() else value
    assert (format(row.operand_a, "f"), format(row.result, "f")) == (stored, stored)


def test_saving_the_same_id_again_keeps_the_first_row(repository: CalculationRepository) -> None:
    assert repository.save(_calculation(0, 1, "3")) is True
    assert repository.save(_calculation(5, 1, "99")) is False

    assert repository.list_page(10, None) == [_calculation(0, 1, "3")]


def test_order_ties_and_keyset_paging_without_repeat_or_skip(
    repository: CalculationRepository,
) -> None:
    assert repository.list_page(10, None) == []
    # Whole seconds next to fractions, and equal times decided by the id.
    offsets = [(0.0, 1), (10.0, 2), (10.0, 3), (10.000001, 4), (20.0, 5)]
    for seconds, number in offsets:
        repository.save(_calculation(seconds, number))

    rows = _pages(repository, 2)

    assert [row.id.int for row in rows] == [5, 4, 3, 2, 1]


def test_a_page_larger_than_one_store_response_is_complete(
    repository: CalculationRepository,
) -> None:
    # A DynamoDB response holds at most 1 MB.
    for number in range(1, 6):
        repository.save(replace(_calculation(number, number), correlation_id="c" * 350_000))

    assert [row.id.int for row in repository.list_page(4, None)] == [5, 4, 3, 2]


def test_a_batch_stores_each_id_once_and_counts_only_new_rows(
    repository: CalculationRepository,
) -> None:
    # More rows than one DynamoDB transaction holds, stored ids among them and a repeated id.
    rows = [_calculation(number, number) for number in range(1, 121)]
    assert repository.save_many(rows[10:13]) == 3

    assert repository.save_many([*rows, _calculation(500, 1, "99")]) == 117
    assert repository.save_many(rows) == 0

    assert repository.list_page(200, None) == rows[::-1]


def test_hostile_and_absent_correlation_ids_are_read_back_as_data(
    repository: CalculationRepository,
) -> None:
    hostile = replace(_calculation(0, 1), correlation_id=HOSTILE)
    absent = replace(_calculation(1, 2), correlation_id=None)

    repository.save(hostile)
    repository.save(absent)

    assert repository.list_page(10, None) == [absent, hostile]


def _canceled(*codes: str) -> ClientError:
    response: Any = {
        "Error": {"Code": "TransactionCanceledException", "Message": "canceled"},
        "CancellationReasons": [{"Code": code} for code in codes],
    }
    return ClientError(response, "TransactWriteItems")


def _refused(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code}}, "TransactWriteItems")


class FailingClient:
    """Raises the given errors in turn (None succeeds); moto does not throttle or conflict."""

    def __init__(self, *errors: Exception | None) -> None:
        self.errors = list(errors)
        self.calls = 0

    def transact_write_items(self, **request: Any) -> None:
        self.calls += 1
        error = self.errors.pop(0) if self.errors else None
        if error is not None:
            raise error

    def query(self, **request: Any) -> None:
        raise EndpointConnectionError(endpoint_url="https://dynamodb.invalid")


@pytest.mark.parametrize(
    "error",
    [
        _canceled("None", "TransactionConflict"),
        _canceled("None", "ThrottlingError"),
        _canceled("None", "ProvisionedThroughputExceeded"),
        _refused("ThrottlingException"),
        _refused("ProvisionedThroughputExceededException"),
        _refused("RequestLimitExceeded"),
        _refused("TransactionInProgressException"),
    ],
)
def test_a_conflicting_or_throttled_save_is_retried(error: ClientError) -> None:
    client = FailingClient(error)
    waits: list[float] = []

    DynamoDbCalculationRepository(client, TABLE, sleep=waits.append).save(_calculation(0, 1))

    assert (client.calls, waits) == (2, [0.05])


@pytest.mark.parametrize(
    ("error", "calls"),
    [
        (_canceled("TransactionConflict", "None"), 4),
        (_canceled("None", "ValidationError"), 1),
        (_refused("AccessDeniedException"), 1),
        (EndpointConnectionError(endpoint_url="https://dynamodb.invalid"), 1),
    ],
    ids=["retries-exhausted", "other-reason", "client-error", "network"],
)
def test_a_save_that_cannot_be_stored_raises(error: Exception, calls: int) -> None:
    client = FailingClient(*[error] * 5)
    repository = DynamoDbCalculationRepository(client, TABLE, sleep=lambda seconds: None)

    with pytest.raises(InfrastructureError):
        repository.save(_calculation(0, 1))

    assert client.calls == calls


def test_a_batch_waits_longer_and_fails_when_a_later_chunk_cannot_be_stored() -> None:
    client = FailingClient(None, *[_refused("ThrottlingException")] * 9)
    waits: list[float] = []
    repository = DynamoDbCalculationRepository(client, TABLE, sleep=waits.append)

    with pytest.raises(InfrastructureError):
        repository.save_many([_calculation(number, number) for number in range(51)])

    assert (client.calls, len(waits), max(waits)) == (10, 8, 5.0)


def test_a_batch_repeated_after_a_later_chunk_failed_stores_every_row_once() -> None:
    store = _dynamodb()
    repository = next(store)
    assert isinstance(repository, DynamoDbCalculationRepository)
    client = repository._client
    write, calls = client.transact_write_items, []

    def second_call_fails(**request: Any) -> Any:
        calls.append(request)
        if len(calls) == 2:
            raise _refused("InternalServerError")
        return write(**request)

    client.transact_write_items = second_call_fails
    rows = [_calculation(number, number) for number in range(1, 61)]

    with pytest.raises(InfrastructureError):
        repository.save_many(rows)

    assert repository.save_many(rows) == 10
    assert repository.list_page(100, None) == rows[::-1]
    store.close()


def test_stored_rows_are_dropped_from_a_throttled_chunk_without_spending_a_retry() -> None:
    client = FailingClient(_canceled("ConditionalCheckFailed", "None", "None", "ThrottlingError"))
    waits: list[float] = []
    repository = DynamoDbCalculationRepository(client, TABLE, sleep=waits.append)

    assert repository.save_many([_calculation(0, 1), _calculation(1, 2)]) == 1
    assert (client.calls, waits) == (2, [])


def test_a_failed_read_raises() -> None:
    with pytest.raises(InfrastructureError):
        DynamoDbCalculationRepository(FailingClient(), TABLE).list_page(5, None)


def test_a_stored_item_that_cannot_be_parsed_raises() -> None:
    class CorruptClient:
        def query(self, **request: Any) -> dict[str, Any]:
            return {"Items": [{"sk": {"S": "not-a-sort-key"}}]}

    with pytest.raises(InfrastructureError):
        DynamoDbCalculationRepository(CorruptClient(), TABLE).list_page(5, None)
