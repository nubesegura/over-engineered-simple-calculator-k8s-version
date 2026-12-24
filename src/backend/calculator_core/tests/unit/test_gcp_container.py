"""Google wiring: every process starts with fake clients and without the AWS SDK."""

import json
from dataclasses import replace

import pytest

from calculator_core.config import gcp_container
from calculator_core.config.settings import load_ingest_settings, load_settings
from tests.unit.test_provider_choice import AWS_LIBRARIES, _run_blocked
from tests.unit.test_settings_gcp import FIRESTORE, INGEST, POSTGRES

FAKES = """
import google.auth
from google.auth.credentials import AnonymousCredentials
google.auth.default = lambda *args, **kwargs: (AnonymousCredentials(), "example-project")
from google.cloud import secretmanager
class Secrets:
    def access_secret_version(self, name, timeout):
        class Payload: data = b"k" * 32
        class Response: payload = Payload
        return Response
secretmanager.SecretManagerServiceClient = Secrets
from calculator_core.adapters.outbound import postgres_repository
postgres_repository.ConnectionPool.open = lambda *args, **kwargs: None
"""


def test_every_process_starts_with_fakes_and_without_the_aws_libraries() -> None:
    history = {**FIRESTORE, "CURSOR_KEY_SECRET_ID": "cursor"}
    _run_blocked(
        AWS_LIBRARIES,
        FAKES
        + f"""
from calculator_core.config import gcp_container, gcp_migrate_job, http_service
from calculator_core.config.settings import load_ingest_settings, load_settings
for workload, env in (("add", {json.dumps(FIRESTORE)}), ("sub", {json.dumps(POSTGRES)}),
                      ("history", {json.dumps(history)})):
    container = http_service.build_container(load_settings(workload, env))
    assert (container.get_history is None) == (workload != "history")
    http_service.build_service_app(container)
worker = gcp_container.build_ingest_worker(load_ingest_settings({json.dumps(INGEST)}))
assert hasattr(worker, "run_forever")
""",
    )


@pytest.mark.parametrize("store", ["dynamodb", "mysql", ""])
def test_an_unknown_store_stops(store: str) -> None:
    settings = replace(load_settings("add", FIRESTORE), data_store=store)
    ingest = replace(load_ingest_settings(INGEST), data_store=store)

    with pytest.raises(ValueError, match="store"):
        gcp_container.build_container(settings)
    with pytest.raises(ValueError, match="store"):
        gcp_container.build_ingest_worker(ingest)


@pytest.mark.parametrize(
    ("value", "path"),
    [("ingest-test", "projects/p/subscriptions/ingest-test"), ("projects/q/x", "projects/q/x")],
)
def test_the_subscription_accepts_a_name_or_a_full_path(value: str, path: str) -> None:
    assert gcp_container.subscription_path("p", value) == path
