"""Stands in for the Firestore service below the real client library (no emulator needed).

Only the calls of the repository: create (`commit`), `batch_write` and an ordered query with a
cursor. The semantics are a reading of the documentation; the emulator run confirms them.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from google.api_core import exceptions
from google.auth.credentials import AnonymousCredentials
from google.cloud import firestore
from google.cloud.firestore_v1 import types
from google.rpc import status_pb2

ALREADY_EXISTS, UNAVAILABLE, PERMISSION_DENIED = 6, 14, 7


class FakeFirestoreService:
    def __init__(self) -> None:
        self.documents: dict[str, types.Document] = {}
        self.batch_sizes: list[int] = []
        # One entry per call, consumed in order: an exception to raise, or for `batch_write`
        # a list with the status code of each write (0 applies it).
        self.failures: list[Exception | list[int] | None] = []

    def client(self) -> firestore.Client:
        client = firestore.Client(
            project="example-project",
            database="history-test",
            credentials=AnonymousCredentials(),  # type: ignore[no-untyped-call]
        )
        client._firestore_api_internal = self
        return client

    def _fail(self) -> list[int] | None:
        failure = self.failures.pop(0) if self.failures else None
        if isinstance(failure, Exception):
            raise failure
        return failure

    def commit(self, request: dict[str, Any], **kwargs: Any) -> types.CommitResponse:
        self._fail()
        [write] = request["writes"]
        assert write.current_document.exists is False
        if write.update.name in self.documents:
            raise exceptions.AlreadyExists("exists")  # type: ignore[no-untyped-call]
        self.documents[write.update.name] = write.update
        return types.CommitResponse(write_results=[types.WriteResult()])

    def batch_write(self, request: dict[str, Any], **kwargs: Any) -> types.BatchWriteResponse:
        planned = self._fail()
        writes = request["writes"]
        self.batch_sizes.append(len(writes))
        codes = []
        for number, write in enumerate(writes):
            assert write.current_document.exists is False
            code = planned[number] if planned else 0
            if code == 0 and write.update.name in self.documents:
                code = ALREADY_EXISTS
            elif code == 0:
                self.documents[write.update.name] = write.update
            codes.append(status_pb2.Status(code=code))
        return types.BatchWriteResponse(
            status=codes, write_results=[types.WriteResult() for _ in writes]
        )

    def run_query(self, request: dict[str, Any], **kwargs: Any) -> Iterator[Any]:
        self._fail()
        query = request["structured_query"]
        assert [(o.field.field_path, o.direction.name) for o in query.order_by] == [
            ("occurred_at", "DESCENDING"),
            ("__name__", "DESCENDING"),
        ]

        def key(document: types.Document) -> tuple[Any, str]:
            return document.fields["occurred_at"].timestamp_value, document.name

        documents = sorted(self.documents.values(), key=key, reverse=True)
        if "start_at" in query:
            assert query.start_at.before is False
            instant, name = query.start_at.values
            after = (instant.timestamp_value, name.reference_value)
            documents = [document for document in documents if key(document) < after]
        now = datetime.now(UTC)
        return iter(
            [
                types.RunQueryResponse(document=document, read_time=now)
                for document in documents[: query.limit]
            ]
        )
