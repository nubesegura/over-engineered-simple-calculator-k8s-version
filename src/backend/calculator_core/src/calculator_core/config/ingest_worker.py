"""Runs the ingestion worker until the pod receives SIGTERM or SIGINT."""

import importlib
import logging
import os
import signal
import threading
from collections.abc import Mapping
from typing import Protocol

from calculator_core.config.observability import configure_logging
from calculator_core.config.settings import (
    GCP_PROVIDER,
    IngestSettings,
    SettingsError,
    load_ingest_settings,
)

logger = logging.getLogger(__name__)


class Worker(Protocol):
    def run_forever(self, stop: threading.Event) -> None: ...


def build_ingest_worker(settings: IngestSettings) -> Worker:
    """Use the composition root of the cloud, imported only now."""
    name = "gcp_container" if settings.cloud_provider == GCP_PROVIDER else "container"
    worker: Worker = importlib.import_module(f"calculator_core.config.{name}").build_ingest_worker(
        settings
    )
    return worker


def _describe(error: Exception, provider: str) -> str:
    if provider == GCP_PROVIDER:
        return type(error).__name__
    from calculator_core.adapters.outbound.aws_errors import describe_error

    return describe_error(error)


def run_ingest_worker(env: Mapping[str, str] | None = None) -> int:
    """Entry of the `ingest` command; returns the process exit code."""
    values = os.environ if env is None else env
    try:
        settings = load_ingest_settings(values)
    except SettingsError as error:
        configure_logging(
            "calculator-ingest",
            values.get("ENVIRONMENT", "unknown"),
            severity=values.get("CLOUD_PROVIDER", "").strip() == GCP_PROVIDER,
        )
        logger.error("%s", error)
        return 1
    configure_logging(
        settings.service_name,
        settings.environment,
        settings.log_level,
        severity=settings.cloud_provider == GCP_PROVIDER,
    )
    stop = threading.Event()
    for signal_number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signal_number, lambda *_: stop.set())
    try:
        build_ingest_worker(settings).run_forever(stop)
    except Exception as error:
        logger.error(
            "The ingestion worker could not start (%s).", _describe(error, settings.cloud_provider)
        )
        return 1
    return 0
