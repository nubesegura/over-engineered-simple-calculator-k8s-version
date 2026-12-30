"""Stopping the worker, with the real client library against a local Pub/Sub stand-in."""

import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import grpc
import pytest
from google.cloud.pubsub_v1 import SubscriberClient, types
from google.protobuf import empty_pb2

from calculator_core.adapters.inbound import pubsub_worker
from calculator_core.adapters.inbound.pubsub_worker import PubSubWorker
from calculator_core.config import gcp_container

SUBSCRIPTION = "projects/example-project/subscriptions/ingest-test"


class FakePubSub:
    """Delivers one message and records the acknowledgements it receives."""

    def __init__(self) -> None:
        self.acknowledged: list[str] = []

    def streaming_pull(self, requests: Iterator[Any], context: grpc.ServicerContext) -> Any:
        next(requests)
        message = types.PubsubMessage(
            message_id="1",
            attributes={
                "eventType": "OBJECT_FINALIZE",
                "bucketId": "ingest-bucket",
                "objectId": "incoming/a.csv",
            },
        )
        yield types.StreamingPullResponse(
            received_messages=[types.ReceivedMessage(ack_id="ack-1", message=message)]
        )
        while context.is_active():
            time.sleep(0.05)

    def acknowledge(self, request: Any, context: grpc.ServicerContext) -> empty_pb2.Empty:
        self.acknowledged.extend(request.ack_ids)
        return empty_pb2.Empty()

    def modify_ack_deadline(self, request: Any, context: grpc.ServicerContext) -> empty_pb2.Empty:
        return empty_pb2.Empty()

    def handlers(self) -> grpc.GenericRpcHandler:
        def unary(method: Any, request: Any) -> grpc.RpcMethodHandler:
            return grpc.unary_unary_rpc_method_handler(
                method,
                request_deserializer=request.deserialize,
                response_serializer=empty_pb2.Empty.SerializeToString,
            )

        return grpc.method_handlers_generic_handler(
            "google.pubsub.v1.Subscriber",
            {
                "StreamingPull": grpc.stream_stream_rpc_method_handler(
                    self.streaming_pull,
                    request_deserializer=types.StreamingPullRequest.deserialize,
                    response_serializer=types.StreamingPullResponse.serialize,
                ),
                "Acknowledge": unary(self.acknowledge, types.AcknowledgeRequest),
                "ModifyAckDeadline": unary(
                    self.modify_ack_deadline, types.ModifyAckDeadlineRequest
                ),
            },
        )


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakePubSub]:
    fake = FakePubSub()
    server = grpc.server(ThreadPoolExecutor(max_workers=4))
    server.add_generic_rpc_handlers((fake.handlers(),))
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    monkeypatch.setenv("PUBSUB_EMULATOR_HOST", f"127.0.0.1:{port}")
    yield fake
    server.stop(grace=None)


def test_the_file_in_progress_is_finished_and_acknowledged_before_the_worker_stops(
    service: FakePubSub,
) -> None:
    started, stop = threading.Event(), threading.Event()
    finished: list[str] = []

    def slow(key: str) -> None:
        started.set()
        time.sleep(1.5)
        finished.append(key)

    subscriber = SubscriberClient()
    subscribe = gcp_container.streaming_subscribe(subscriber, SUBSCRIPTION)
    worker = PubSubWorker(subscribe, "ingest-bucket", slow)
    thread = threading.Thread(target=worker.run_forever, args=(stop,))
    thread.start()
    assert started.wait(10)

    stop.set()
    thread.join(15)

    assert not thread.is_alive()
    assert finished == ["incoming/a.csv"]
    assert service.acknowledged == ["ack-1"]
    subscriber.close()


class SlowStream:
    """A stream whose file does not finish in time."""

    def __init__(self) -> None:
        self.calls: list[object] = []

    def done(self) -> bool:
        return False

    def cancel(self) -> None:
        self.calls.append("cancel")

    def result(self, timeout: float) -> None:
        self.calls.append(timeout)
        raise TimeoutError


def test_the_wait_for_the_file_in_progress_ends_before_the_pod_is_killed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    stream, stop = SlowStream(), threading.Event()

    def subscribe(callback: object) -> SlowStream:
        stop.set()
        return stream

    PubSubWorker(subscribe, "ingest-bucket", print).run_forever(stop)

    assert stream.calls == ["cancel", pubsub_worker.SHUTDOWN_WAIT_SECONDS]
    assert "delivered again" in caplog.text
