"""Composition root of the Google Cloud deployment; no AWS library is imported."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from google.cloud import firestore, secretmanager
from google.cloud.pubsub_v1 import SubscriberClient
from google.cloud.pubsub_v1.subscriber.scheduler import ThreadScheduler
from google.cloud.pubsub_v1.types import FlowControl
from google.cloud.storage import Client as StorageClient

from calculator_core.adapters.inbound.pubsub_worker import PubSubWorker, Subscribe
from calculator_core.adapters.outbound.cloudsql_iam_credentials import default_provider
from calculator_core.adapters.outbound.firestore_repository import FirestoreCalculationRepository
from calculator_core.adapters.outbound.gcp_secret_provider import GcpSecretCursorKeyProvider
from calculator_core.adapters.outbound.gcs_object_store import GcsObjectStore
from calculator_core.adapters.outbound.log_notifier import LogErrorNotifier
from calculator_core.adapters.outbound.postgres_repository import (
    PostgresCalculationRepository,
    create_pool,
)
from calculator_core.adapters.outbound.system import SystemClock, UuidGenerator
from calculator_core.adapters.outbound.throttled_notifier import ThrottledErrorNotifier
from calculator_core.application.ingest_csv import IngestCsv
from calculator_core.application.ports.calculation_repository import CalculationRepository
from calculator_core.application.ports.error_notifier import ErrorNotifier
from calculator_core.application.use_cases.get_history import GetHistory
from calculator_core.application.use_cases.perform_calculation import PerformCalculation
from calculator_core.config.settings import (
    FIRESTORE_STORE,
    HISTORY_WORKLOAD,
    POSTGRES_STORE,
    GcpSettings,
    IngestSettings,
    Settings,
)
from calculator_core.config.wiring import Container
from calculator_core.domain.history import CursorCodec

# The client keeps extending the deadline of a message while its file is processed, up to this.
MAX_PROCESSING_SECONDS = 3600


def _gcp(settings: Settings | IngestSettings) -> GcpSettings:
    if settings.gcp is None:
        raise ValueError("The Google settings are missing.")
    return settings.gcp


def _repository(settings: Settings | IngestSettings) -> CalculationRepository:
    gcp = _gcp(settings)
    if settings.data_store == FIRESTORE_STORE:
        client = firestore.Client(project=gcp.project_id, database=gcp.firestore_database)
        return FirestoreCalculationRepository(client)
    if settings.data_store == POSTGRES_STORE:
        tuning = settings.database
        pool = create_pool(
            settings.db_host,
            settings.db_port,
            settings.db_name,
            settings.ssl_root_cert,
            default_provider(gcp.db_user),
            connect_timeout=tuning.connect_timeout_seconds,
            pool_timeout=tuning.pool_timeout_seconds,
            max_waiting=tuning.pool_max_waiting,
        )
        return PostgresCalculationRepository(pool)
    raise ValueError("Unknown data store.")


def _notifier(settings: Settings | IngestSettings) -> ErrorNotifier:
    return ThrottledErrorNotifier(LogErrorNotifier(), settings.alert_throttle_seconds)


def build_container(settings: Settings) -> Container:
    """Wire the adapters; only the history workload reads the cursor key."""
    gcp = _gcp(settings)
    repository = _repository(settings)
    notifier = _notifier(settings)
    if settings.workload != HISTORY_WORKLOAD:
        calculation = PerformCalculation(repository, SystemClock(), UuidGenerator())
        return Container(settings, notifier, calculation, None)
    key = GcpSecretCursorKeyProvider(
        gcp.project_id, gcp.cursor_key_secret_id, secretmanager.SecretManagerServiceClient()
    ).get()
    return Container(settings, notifier, None, GetHistory(repository, CursorCodec(key)))


def subscription_path(project_id: str, subscription: str) -> str:
    if subscription.startswith("projects/"):
        return subscription
    return f"projects/{project_id}/subscriptions/{subscription}"


def streaming_subscribe(subscriber: SubscriberClient, path: str) -> Subscribe:
    """Open streams that take one file at a time and finish it before they close."""

    def subscribe(callback: Callable[[Any], None]) -> Any:
        # One message and one thread: the memory limit is sized for a single file.
        return subscriber.subscribe(
            path,
            callback=callback,
            flow_control=FlowControl(max_messages=1, max_lease_duration=MAX_PROCESSING_SECONDS),
            scheduler=ThreadScheduler(ThreadPoolExecutor(max_workers=1)),
            # Without it the library stops while the file is processed and drops its ack.
            await_callbacks_on_shutdown=True,
        )

    return subscribe


def build_ingest_worker(settings: IngestSettings) -> PubSubWorker:
    """Wire the ingestion worker: subscription, use case, bucket, store and alerts."""
    gcp = _gcp(settings)
    repository = _repository(settings)
    bucket = StorageClient(project=gcp.project_id).bucket(settings.bucket)
    use_case = IngestCsv(
        GcsObjectStore(bucket),
        repository,
        _notifier(settings),
        settings.service_name,
        settings.environment,
        settings.batch_size,
    )
    path = subscription_path(gcp.project_id, gcp.ingest_subscription)
    subscribe = streaming_subscribe(SubscriberClient(), path)
    return PubSubWorker(subscribe, settings.bucket, use_case.execute)
