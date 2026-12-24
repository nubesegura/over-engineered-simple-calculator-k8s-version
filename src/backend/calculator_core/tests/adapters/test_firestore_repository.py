"""Failures of Firestore: partial batches, retries and unreadable documents."""

from dataclasses import replace
from typing import Any
from uuid import UUID

import pytest
from google.api_core import exceptions

from calculator_core.adapters.outbound.firestore_repository import FirestoreCalculationRepository
from calculator_core.application.errors import InfrastructureError
from calculator_core.domain.calculation import Calculation
from tests.adapters.test_repository_contract import _calculation
from tests.fakes_firestore import (
    ALREADY_EXISTS,
    PERMISSION_DENIED,
    UNAVAILABLE,
    FakeFirestoreService,
)


def _unavailable() -> Exception:
    return exceptions.ServiceUnavailable("down")  # type: ignore[no-untyped-call]


def _rows(count: int) -> list[Calculation]:
    return [_calculation(number, number) for number in range(1, count + 1)]


def _repository(
    service: FakeFirestoreService, waits: list[float] | None = None, batch_size: int = 500
) -> FirestoreCalculationRepository:
    sleeps = [] if waits is None else waits
    return FirestoreCalculationRepository(
        service.client(), batch_size=batch_size, sleep=sleeps.append
    )


def test_the_document_holds_exact_texts_under_the_calculation_id() -> None:
    service = FakeFirestoreService()

    _repository(service).save(replace(_calculation(0, 1, "2.500"), correlation_id=None))

    [(name, document)] = service.documents.items()
    assert name.endswith(f"/databases/history-test/documents/calculations/{UUID(int=1)}")
    assert set(document.fields) == {"occurred_at", "operation", "operand_a", "operand_b", "result"}
    assert document.fields["result"].string_value == "2.500"


def test_a_large_batch_is_sent_in_groups_of_500() -> None:
    service = FakeFirestoreService()

    assert _repository(service).save_many(_rows(1001)) == 1001
    assert service.batch_sizes == [500, 500, 1]


def test_only_the_writes_with_a_temporary_status_are_sent_again() -> None:
    service = FakeFirestoreService()
    service.failures = [[0, UNAVAILABLE, ALREADY_EXISTS], _unavailable()]
    waits: list[float] = []

    assert _repository(service, waits).save_many(_rows(3)) == 2
    assert service.batch_sizes == [3, 1]
    assert waits == [0.05, 0.1]
    assert len(service.documents) == 2  # the third one was reported as already stored


@pytest.mark.parametrize(
    ("failures", "calls"),
    [
        ([[0, PERMISSION_DENIED]], 1),
        ([[UNAVAILABLE, UNAVAILABLE]] + [[UNAVAILABLE, UNAVAILABLE]] * 8, 9),
        ([exceptions.Forbidden("no")], 0),  # type: ignore[no-untyped-call]
    ],
    ids=["permanent-status", "retries-exhausted", "refused-request"],
)
def test_a_batch_that_cannot_be_stored_raises(failures: list[Any], calls: int) -> None:
    service = FakeFirestoreService()
    service.failures = failures

    with pytest.raises(InfrastructureError):
        _repository(service).save_many(_rows(2))

    assert len(service.batch_sizes) == calls


def test_a_batch_repeated_after_a_partial_failure_completes_it() -> None:
    service = FakeFirestoreService()
    service.failures = [None, [PERMISSION_DENIED, 0]]
    repository = _repository(service, batch_size=2)
    with pytest.raises(InfrastructureError):
        repository.save_many(_rows(4))

    assert repository.save_many(_rows(4)) == 1
    assert len(service.documents) == 4


def test_a_request_retries_three_times_and_then_fails() -> None:
    service = FakeFirestoreService()
    waits: list[float] = []
    repository = _repository(service, waits)

    service.failures = [_unavailable()]
    assert repository.save(_calculation(0, 1)) is True
    for call in (
        lambda: repository.save(_calculation(0, 2)),
        lambda: repository.list_page(5, None),
    ):
        service.failures = [_unavailable() for _ in range(4)]
        with pytest.raises(InfrastructureError):
            call()
    assert len(waits) == 7


def test_a_document_that_cannot_be_parsed_raises() -> None:
    service = FakeFirestoreService()
    repository = _repository(service)
    repository.save(_calculation(0, 1))
    [document] = service.documents.values()
    del document.fields["result"]

    with pytest.raises(InfrastructureError):
        repository.list_page(5, None)
