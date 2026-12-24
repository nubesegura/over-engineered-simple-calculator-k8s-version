"""Consumer of Cloud Storage notifications delivered by Pub/Sub, one message at a time.

A message is acknowledged only after its file was handled (including a business rejection) or
when it can never succeed. When the handler raises, the message is returned for another
attempt; after the configured number of attempts Pub/Sub moves it to the dead-letter topic.
The client library renews the deadline while the file is processed.
"""

import logging
import threading
from collections.abc import Callable, Mapping
from typing import Any

logger = logging.getLogger(__name__)

ERROR_PAUSE_SECONDS = 5.0
_CHECK_SECONDS = 1.0
# Wait for the file in progress on stop: below the termination grace period of the pod (30 s).
SHUTDOWN_WAIT_SECONDS = 25.0
_NEW_OBJECT_EVENT = "OBJECT_FINALIZE"

# Opens a streaming pull that calls back with each message and returns its future.
Subscribe = Callable[[Callable[[Any], None]], Any]


class PubSubWorker:
    def __init__(
        self,
        subscribe: Subscribe,
        bucket: str,
        handler: Callable[[str], object],
        error_pause_seconds: float = ERROR_PAUSE_SECONDS,
    ) -> None:
        self._subscribe = subscribe
        self._bucket = bucket
        self._handler = handler
        self._error_pause_seconds = error_pause_seconds

    def run_forever(self, stop: threading.Event) -> None:
        """Keep a stream open until `stop`; an unfinished message is delivered again.

        The stream must be opened so that it ends only after the running callback: an
        acknowledgement sent after the library stopped is discarded.
        """
        while not stop.is_set():
            stream = None
            try:
                stream = self._subscribe(self.on_message)
                while not stop.wait(_CHECK_SECONDS):
                    if stream.done():
                        stream.result()
                        break
            except Exception:  # the loop must survive a broken stream
                logger.exception("The subscription could not be read; retrying shortly.")
            finally:
                if stream is not None:
                    self._close(stream)
            stop.wait(self._error_pause_seconds)

    def _close(self, stream: Any) -> None:
        stream.cancel()
        try:
            stream.result(timeout=SHUTDOWN_WAIT_SECONDS)
        except TimeoutError:
            logger.warning("The file in progress did not finish; it will be delivered again.")
        except Exception as error:  # the stream had already failed
            logger.info("The stream ended with an error (%s).", type(error).__name__)

    def on_message(self, message: Any) -> None:
        key = self._object_key(message.attributes)
        if key is None:
            logger.error("A message was not a new object of the ingestion bucket and was dropped.")
            message.ack()
            return
        try:
            self._handler(key)
        except Exception:  # infrastructure failure: return the message for a retry
            logger.exception("A file could not be processed; the message will be delivered again.")
            message.nack()
            return
        message.ack()

    def _object_key(self, attributes: Mapping[str, str]) -> str | None:
        """The name as the store sends it: unlike S3 notifications it is not URL encoded."""
        if attributes.get("eventType") != _NEW_OBJECT_EVENT:
            return None
        if attributes.get("bucketId") != self._bucket:
            return None
        return attributes.get("objectId") or None
