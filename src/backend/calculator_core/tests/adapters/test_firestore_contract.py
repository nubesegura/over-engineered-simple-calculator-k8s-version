"""The repository contract of the other stores, run against Firestore.

The cases are imported, not copied. `fake` answers below the client library; `emulator` runs
when `FIRESTORE_EMULATOR_HOST` points to a running emulator and is skipped otherwise.
"""

import os
import uuid
from collections.abc import Iterator

import pytest
from google.auth.credentials import AnonymousCredentials
from google.cloud import firestore

from calculator_core.adapters.outbound.firestore_repository import FirestoreCalculationRepository
from calculator_core.application.ports.calculation_repository import CalculationRepository
from tests.adapters.test_repository_contract import (
    test_a_batch_stores_each_id_once_and_counts_only_new_rows,
    test_a_page_larger_than_one_store_response_is_complete,
    test_hostile_and_absent_correlation_ids_are_read_back_as_data,
    test_order_ties_and_keyset_paging_without_repeat_or_skip,
    test_saved_calculation_is_read_back_unchanged,
    test_saving_the_same_id_again_keeps_the_first_row,
)
from tests.fakes_firestore import FakeFirestoreService

__all__ = [
    "test_a_batch_stores_each_id_once_and_counts_only_new_rows",
    "test_a_page_larger_than_one_store_response_is_complete",
    "test_hostile_and_absent_correlation_ids_are_read_back_as_data",
    "test_order_ties_and_keyset_paging_without_repeat_or_skip",
    "test_saved_calculation_is_read_back_unchanged",
    "test_saving_the_same_id_again_keeps_the_first_row",
]


@pytest.fixture(params=["fake", "emulator"])
def repository(request: pytest.FixtureRequest) -> Iterator[CalculationRepository]:
    if request.param == "fake":
        yield FirestoreCalculationRepository(FakeFirestoreService().client(), batch_size=50)
        return
    if not os.environ.get("FIRESTORE_EMULATOR_HOST"):
        pytest.skip("FIRESTORE_EMULATOR_HOST is not set")
    client = firestore.Client(project="example-project", credentials=AnonymousCredentials())  # type: ignore[no-untyped-call]
    collection = f"contract-{uuid.uuid4().hex}"
    yield FirestoreCalculationRepository(client, collection=collection, batch_size=50)
