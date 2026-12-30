"""Builds and starts one HTTPS workload: container, ASGI app and uvicorn with self-signed TLS.

The command-line dispatcher (task 4.5) calls `run_http_service(workload)`.
"""

import importlib
import os
from collections.abc import Mapping
from pathlib import Path

import uvicorn
from starlette.types import ASGIApp

from calculator_core.adapters.inbound.http_app import (
    API_PREFIXES,
    CalculationRoute,
    HttpAppConfig,
    create_app,
)
from calculator_core.adapters.inbound.self_signed_tls import self_signed_files
from calculator_core.application.ports.token_verifier import TokenVerifier
from calculator_core.config.observability import configure_logging, set_request_context
from calculator_core.config.settings import (
    BACKEND_NAME,
    GCP_PROVIDER,
    Settings,
    load_settings,
)
from calculator_core.config.wiring import Container
from calculator_core.domain.operation import Operation

PORT = 8443
# Longer than the load balancer idle timeout (60 s by default), or it would reuse closed sockets.
KEEP_ALIVE_SECONDS = 65
TLS_DIRECTORY = "/tmp"  # noqa: S108 - the writable volume the chart mounts at /tmp
GCP_BACKEND_NAME = "gke"
GCP_API_PREFIXES = ("/api/v1", "/api/gke/v1")


def build_container(settings: Settings) -> Container:
    """Use the composition root of the cloud, imported only now."""
    name = "gcp_container" if settings.cloud_provider == GCP_PROVIDER else "container"
    container: Container = importlib.import_module(
        f"calculator_core.config.{name}"
    ).build_container(settings)
    return container


def _token_verifier(settings: Settings) -> TokenVerifier | None:
    """AWS checks the token at the load balancer; on Google it is always checked here."""
    if settings.gcp is None:
        return None
    from calculator_core.adapters.outbound.cognito_token_verifier import CognitoTokenVerifier

    return CognitoTokenVerifier(settings.gcp.cognito_issuer, settings.gcp.cognito_client_id)


def build_service_app(container: Container, verifier: TokenVerifier | None = None) -> ASGIApp:
    """Mount only the routes of the container's workload."""
    settings = container.settings
    on_gcp = settings.cloud_provider == GCP_PROVIDER
    config = HttpAppConfig(
        service_name=settings.service_name,
        environment=settings.environment,
        cors_allowed_origin=settings.allowed_origin,
        backend_name=GCP_BACKEND_NAME if on_gcp else BACKEND_NAME,
        api_prefixes=GCP_API_PREFIXES if on_gcp else API_PREFIXES,
        trace_context=on_gcp,
    )
    calculation = None
    if container.perform_calculation is not None:
        calculation = CalculationRoute(Operation(settings.workload), container.perform_calculation)
    return create_app(
        config,
        container.notifier,
        set_request_context,
        calculation=calculation,
        history=container.get_history,
        verifier=verifier or _token_verifier(settings),
    )


def run_http_service(workload: str, env: Mapping[str, str] | None = None) -> None:
    settings = load_settings(workload, os.environ if env is None else env)
    configure_logging(
        settings.service_name,
        settings.environment,
        settings.log_level,
        severity=settings.cloud_provider == GCP_PROVIDER,
    )
    app = build_service_app(build_container(settings))
    with self_signed_files(settings.service_name, Path(TLS_DIRECTORY)) as files:
        uvicorn.run(
            app,
            host="0.0.0.0",  # noqa: S104 - pod interface; network policies limit access
            port=PORT,
            ssl_certfile=str(files.certificate),
            ssl_keyfile=str(files.key),
            timeout_keep_alive=KEEP_ALIVE_SECONDS,
            log_config=None,
            access_log=False,
        )
