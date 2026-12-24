"""The Google ingestion worker: acknowledged only at the end, safe to repeat, bounded memory."""

import threading
import tracemalloc
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from calculator_core.adapters.inbound.pubsub_worker import PubSubWorker
from calculator_core.adapters.outbound.gcs_object_store import GcsObjectStore
from calculator_core.application.ingest_csv import MAX_FILE_BYTES, IngestCsv
from tests.fakes import InMemoryCalculationRepository, RecordingNotifier
from tests.fakes_gcs import FakeBucket

BUCKET = "ingest-bucket"
HEADER = b"operation,operand_a,operand_b,occurred_at\n"


class Message:
    def __init__(self, key: str | None, events: list[str] | None = None, **changes: str) -> None:
        self.attributes = {"eventType": "OBJECT_FINALIZE", "bucketId": BUCKET, **changes}
        if key is not None:
            self.attributes["objectId"] = key
        self.events = [] if events is None else events

    def ack(self) -> None:
        self.events.append("ack")

    def nack(self) -> None:
        self.events.append("nack")


def _worker(handler: Callable[[str], object], subscribe: Any = None) -> PubSubWorker:
    return PubSubWorker(subscribe, BUCKET, handler, error_pause_seconds=0)


def test_the_key_is_passed_as_it_is_and_acknowledged_only_after_the_file() -> None:
    events: list[str] = []
    key = "incoming/a+b%20c d.csv"

    _worker(events.append).on_message(Message(key, events))

    assert events == [key, "ack"]


def test_a_failure_leaves_the_message_for_another_attempt(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def fail(key: str) -> None:
        raise RuntimeError("down")

    message = Message("incoming/a.csv")
    _worker(fail).on_message(message)

    assert message.events == ["nack"]


@pytest.mark.parametrize(
    "message",
    [
        Message(None),
        Message("incoming/a.csv", eventType="OBJECT_DELETE"),
        Message("incoming/a.csv", bucketId="another-bucket"),
    ],
)
def test_a_message_that_can_never_succeed_is_dropped(message: Message) -> None:
    handled: list[str] = []

    _worker(handled.append).on_message(message)

    assert (message.events, handled) == (["ack"], [])


def test_the_same_event_twice_stores_the_rows_once_and_both_are_acknowledged() -> None:
    bucket = FakeBucket({"incoming/a.csv": HEADER + b"add,1,2,2026-01-01T00:00:00Z\n"})
    repository = InMemoryCalculationRepository()
    use_case = IngestCsv(GcsObjectStore(bucket), repository, RecordingNotifier(), "s", "dev")
    worker = _worker(use_case.execute)
    first, second = Message("incoming/a.csv"), Message("incoming/a.csv")

    worker.on_message(first)
    worker.on_message(second)

    assert first.events == second.events == ["ack"]
    assert len(repository.rows) == 1
    assert list(bucket.objects) == ["processed/a.csv"]


class Stream:
    def __init__(self, error: Exception | None, stop: threading.Event) -> None:
        self.error, self.stop, self.cancelled = error, stop, False

    def done(self) -> bool:
        if self.error is None:
            self.stop.set()
        return self.error is not None

    def result(self, timeout: float | None = None) -> None:
        if self.error is not None:
            raise self.error

    def cancel(self) -> None:
        self.cancelled = True
        if self.error is None:
            self.stop.set()


def test_a_broken_stream_is_opened_again_until_the_stop_signal() -> None:
    stop = threading.Event()
    streams: list[Stream] = []

    def subscribe(callback: object) -> Stream:
        streams.append(Stream(None if streams else RuntimeError("stream closed"), stop))
        return streams[-1]

    _worker(print, subscribe).run_forever(stop)

    assert [stream.cancelled for stream in streams] == [True, True]


class CountingRepository(InMemoryCalculationRepository):
    """Counts without keeping the rows, so that only the worker's memory is measured."""

    def save_many(self, calculations: Any) -> int:
        return len(calculations)


def test_a_file_of_the_largest_size_stays_under_the_memory_limit_of_the_chart() -> None:
    """Python objects only: `tracemalloc` does not see the native memory of protobuf or gRPC,
    and the repository here keeps and serializes nothing. It is not a measure of the process.
    """
    chart = Path(__file__).resolve().parents[5] / "chart" / "values.yaml"
    limit = yaml.safe_load(chart.read_text())["resourceProfiles"]["ingest"]["limits"]["memory"]
    limit_bytes = int(limit.removesuffix("Mi")) * 1024 * 1024
    # The shortest distinct valid rows: the largest number of rows a file can hold.
    body = bytearray(HEADER)
    number = 0
    while True:
        row = f"add,{number},1,2026-01-01T00:00Z\n".encode()
        if len(body) + len(row) > MAX_FILE_BYTES:
            break
        body += row
        number += 1
    bucket = FakeBucket({"incoming/big.csv": bytes(body)})
    use_case = IngestCsv(
        GcsObjectStore(bucket), CountingRepository(), RecordingNotifier(), "s", "dev"
    )
    message = Message("incoming/big.csv")
    del body

    tracemalloc.start()
    try:
        _worker(use_case.execute).on_message(message)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert message.events == ["ack"]
    # Half of the limit is left for the interpreter and the client libraries.
    assert peak < limit_bytes / 2, f"peak {peak // 2**20} MiB"
