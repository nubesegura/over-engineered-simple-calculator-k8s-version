"""PostgreSQL statement shape, without a database.

The behavior against a real database is in `test_repository_contract.py`.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from calculator_core.adapters.outbound.postgres_repository import PostgresCalculationRepository
from calculator_core.application.errors import InfrastructureError
from calculator_core.domain.calculation import Calculation
from calculator_core.domain.history import HistoryCursor
from calculator_core.domain.operation import Operation
from tests.fakes import FIXED_NOW

HOSTILE = "x'); DROP TABLE calculations;--"


def _calculation(seconds: int, number: int, result: str = "3", **extra: Any) -> Calculation:
    values: dict[str, Any] = {
        "id": UUID(int=number),
        "operation": Operation.DIV,
        "operand_a": Decimal("1.5"),
        "operand_b": Decimal("0.5"),
        "result": Decimal(result),
        "occurred_at": FIXED_NOW + timedelta(seconds=seconds),
        "correlation_id": "corr",
    }
    return Calculation(**{**values, **extra})


class RecordingConnection:
    def __init__(self, fail: bool) -> None:
        self.fail = fail
        self.rowcount = 1
        self.statements: list[tuple[str, tuple[Any, ...]]] = []
        self.batches: list[tuple[str, list[tuple[Any, ...]]]] = []

    def cursor(self) -> RecordingConnection:
        return self

    def __enter__(self) -> RecordingConnection:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def executemany(self, query: str, rows: list[tuple[Any, ...]]) -> None:
        if self.fail:
            raise psycopg.OperationalError("connection lost")
        self.batches.append((query, rows))
        self.rowcount = len(rows)

    def execute(self, query: str, params: tuple[Any, ...]) -> RecordingConnection:
        if self.fail:
            raise psycopg.OperationalError("connection lost")
        self.statements.append((query, params))
        return self

    def fetchall(self) -> list[tuple[Any, ...]]:
        return []


class RecordingPool:
    def __init__(self, fail: bool = False) -> None:
        self.connection_in_use = RecordingConnection(fail)

    @contextmanager
    def connection(self) -> Iterator[RecordingConnection]:
        yield self.connection_in_use


def _repository(pool: RecordingPool) -> PostgresCalculationRepository:
    return PostgresCalculationRepository(cast("ConnectionPool[Any]", pool))


def test_statements_are_constants_and_values_travel_only_as_parameters() -> None:
    pool = RecordingPool()
    repository = _repository(pool)

    repository.save(_calculation(0, 1, correlation_id=HOSTILE))
    repository.list_page(10, HistoryCursor(FIXED_NOW, UUID(int=7)))

    statements = pool.connection_in_use.statements
    for query, params in statements:
        assert query.count("%s") == len(params)
        assert "DROP TABLE" not in query
        assert str(UUID(int=1)) not in query
    assert "ON CONFLICT (calculation_id) DO NOTHING" in statements[0][0]
    assert "(occurred_at, calculation_id) < (%s, %s)" in statements[1][0]


def test_driver_failures_become_infrastructure_errors() -> None:
    repository = _repository(RecordingPool(fail=True))

    with pytest.raises(InfrastructureError):
        repository.save(_calculation(0, 1))
    with pytest.raises(InfrastructureError):
        repository.list_page(5, None)


def test_a_batch_is_one_statement_execution_with_bound_values() -> None:
    pool = RecordingPool()
    repository = _repository(pool)

    written = repository.save_many([_calculation(0, 1), _calculation(1, 2, correlation_id=HOSTILE)])

    assert written == 2
    ((query, rows),) = pool.connection_in_use.batches
    assert "ON CONFLICT (calculation_id) DO NOTHING" in query
    assert query.count("%s") == len(rows[0])
    assert [row[0] for row in rows] == [UUID(int=1), UUID(int=2)]
    assert HOSTILE not in query


def test_a_batch_driver_failure_becomes_an_infrastructure_error() -> None:
    with pytest.raises(InfrastructureError):
        _repository(RecordingPool(fail=True)).save_many([_calculation(0, 1)])
