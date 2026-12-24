"""Object storage, cursor secret and alerts of the Google deployment, with fakes."""

import io
import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest
from google.api_core import exceptions

from calculator_core.adapters.outbound.gcp_secret_provider import GcpSecretCursorKeyProvider
from calculator_core.adapters.outbound.gcs_object_store import GcsObjectStore
from calculator_core.adapters.outbound.log_notifier import LogErrorNotifier
from calculator_core.adapters.outbound.throttled_notifier import ThrottledErrorNotifier
from calculator_core.application.errors import InfrastructureError, InvalidQueryError
from calculator_core.application.ports.error_notifier import InternalErrorReport
from calculator_core.config.observability import JsonFormatter
from calculator_core.domain.errors import InvalidCursorError
from calculator_core.domain.history import CursorCodec, cursor_for
from tests.adapters.test_repository_contract import _calculation
from tests.fakes_gcs import FakeBucket


def test_a_read_is_bounded_and_a_missing_or_empty_object_is_told_apart() -> None:
    bucket = FakeBucket({"incoming/a.csv": b"0123456789", "incoming/empty.csv": b""})
    store = GcsObjectStore(bucket)

    assert store.read("incoming/a.csv", 4) == b"01234"
    assert store.read("incoming/a.csv", 100) == b"0123456789"
    assert store.read("incoming/empty.csv", 100) == b""
    assert store.read("incoming/gone.csv", 100) is None


def test_put_and_move_and_a_move_whose_source_was_already_deleted() -> None:
    bucket = FakeBucket({"incoming/a b+%20.csv": b"x"})
    store = GcsObjectStore(bucket)

    store.put("reports/a.txt", b"report")
    store.move("incoming/a b+%20.csv", "processed/a b+%20.csv")

    assert bucket.objects == {"reports/a.txt": b"report", "processed/a b+%20.csv": b"x"}
    bucket.objects["incoming/b.csv"] = b"y"
    bucket.failures["delete"] = exceptions.NotFound("gone")  # type: ignore[no-untyped-call]
    store.move("incoming/b.csv", "processed/b.csv")


@pytest.mark.parametrize("action", ["download", "upload", "copy", "delete"])
def test_a_storage_failure_is_an_infrastructure_error_logged_by_type(
    action: str, caplog: pytest.LogCaptureFixture
) -> None:
    bucket = FakeBucket({"incoming/a.csv": b"x"})
    bucket.failures[action] = exceptions.Forbidden("private detail")  # type: ignore[no-untyped-call]
    store = GcsObjectStore(bucket)

    with pytest.raises(InfrastructureError):
        if action == "download":
            store.read("incoming/a.csv", 10)
        elif action == "upload":
            store.put("reports/a.txt", b"r")
        else:
            store.move("incoming/a.csv", "processed/a.csv")

    assert "Forbidden" in caplog.text
    assert "private detail" not in caplog.text


class FakeSecretClient:
    def __init__(self, data: bytes | Exception) -> None:
        self.data = data
        self.names: list[str] = []

    def access_secret_version(self, name: str, timeout: float) -> Any:
        self.names.append(name)
        if isinstance(self.data, Exception):
            raise self.data
        payload = type("Payload", (), {"data": self.data})
        return type("Response", (), {"payload": payload})


@pytest.mark.parametrize(
    ("secret_id", "name"),
    [
        ("cursor", "projects/example/secrets/cursor/versions/latest"),
        ("projects/other/secrets/c", "projects/other/secrets/c/versions/latest"),
        ("projects/other/secrets/c/versions/3", "projects/other/secrets/c/versions/3"),
    ],
)
def test_the_cursor_key_is_read_once(secret_id: str, name: str) -> None:
    client = FakeSecretClient(json.dumps({"cursor_key": "k" * 32}).encode())
    provider = GcpSecretCursorKeyProvider("example", secret_id, client)

    assert provider.get() == provider.get() == b"k" * 32
    assert client.names == [name]


@pytest.mark.parametrize(
    "data",
    [exceptions.NotFound("x"), b"", b"\xff\xfe", b'{"other": 1}'],  # type: ignore[no-untyped-call]
    ids=["unreadable", "empty", "not-text", "no-field"],
)
def test_an_unusable_cursor_secret_stops_the_start(data: bytes | Exception) -> None:
    with pytest.raises(InfrastructureError):
        GcpSecretCursorKeyProvider("example", "cursor", FakeSecretClient(data)).get()


def test_a_cursor_signed_with_another_key_is_rejected() -> None:
    theirs = CursorCodec(b"a" * 32).encode(cursor_for(_calculation(0, 1)))
    ours = CursorCodec(GcpSecretCursorKeyProvider("p", "s", FakeSecretClient(b"b" * 32)).get())

    with pytest.raises((InvalidCursorError, InvalidQueryError)):
        ours.decode(theirs)


@pytest.fixture
def lines() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter("calculator-add", "dev", severity=True))
    root = logging.getLogger()
    root.addHandler(handler)
    level = root.level
    root.setLevel(logging.CRITICAL)  # an alert is written whatever the log level says
    yield stream
    root.setLevel(level)
    root.removeHandler(handler)


def test_an_alert_is_one_json_line_and_at_most_one_per_type_in_five_minutes(
    lines: io.StringIO,
) -> None:
    now = [0.0]
    notifier = ThrottledErrorNotifier(LogErrorNotifier(), 300, monotonic=lambda: now[0])
    report = InternalErrorReport(
        "calculator-add", "dev", "Boom", "authorization: Bearer abc" + "x" * 2000, "trace-1"
    )

    for moment in (0.0, 1.0, 299.0, 300.0):
        now[0] = moment
        notifier.notify(report)

    first, second = [json.loads(line) for line in lines.getvalue().splitlines()]
    assert (first["severity"], first["event"]) == ("ERROR", "internal_error")
    assert (first["error_type"], first["correlation_id"]) == ("Boom", "trace-1")
    assert "Bearer abc" not in first["error_message"]
    assert len(first["error_message"]) <= 1000
    assert second["event"] == "internal_error"


def test_a_failure_while_alerting_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise OSError("closed")

    monkeypatch.setattr(logging.getLogger("calculator_core.alerts"), "error", broken)

    LogErrorNotifier().notify(InternalErrorReport("s", "dev", "Boom", "m", None))
