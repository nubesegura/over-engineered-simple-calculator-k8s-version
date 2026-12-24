"""Settings of the Google Cloud deployment; the AWS ones stay as they are."""

import pytest

from calculator_core.config.settings import (
    GcpSettings,
    SettingsError,
    load_cloud_provider,
    load_ingest_settings,
    load_settings,
)

ISSUER = "https://cognito-idp.us-east-2.amazonaws.com/us-east-2_ExamplePool"
FIRESTORE = {
    "CLOUD_PROVIDER": "gcp",
    "GCP_PROJECT_ID": "example-project",
    "DATA_STORE": "firestore",
    "FIRESTORE_DATABASE": "history-test",
    "ALLOWED_ORIGIN": "https://app.example.test",
    "COGNITO_ISSUER": ISSUER,
    "COGNITO_CLIENT_ID": "exampleclientid",
}
POSTGRES = {
    **{k: v for k, v in FIRESTORE.items() if k != "FIRESTORE_DATABASE"},
    "DATA_STORE": "postgres",
    "DB_HOST": "db.internal",
    "DB_NAME": "calculator",
    "DB_USER": "calc-database-user",
    "SSL_ROOT_CERT": "/app/ca.pem",
}
INGEST = {
    "CLOUD_PROVIDER": "gcp",
    "GCP_PROJECT_ID": "example-project",
    "DATA_STORE": "firestore",
    "FIRESTORE_DATABASE": "history-test",
    "INGEST_SUBSCRIPTION": "ingest-test",
    "INGEST_BUCKET": "ingest-bucket",
}
AWS = {
    "AWS_REGION": "us-east-2",
    "ALERTS_TOPIC_ARN": "arn:aws:sns:us-east-2:000000000000:alerts",
    "APP_SECRET_ARN": "arn:aws:secretsmanager:us-east-2:000000000000:secret:app",
    "DB_HOST": "db.internal",
    "DB_NAME": "calculator",
    "ALLOWED_ORIGIN": "https://app.example.test",
    "SSL_ROOT_CERT": "/app/db-trust-bundle.pem",
}


@pytest.mark.parametrize("extra", [{}, {"CLOUD_PROVIDER": "aws"}, {"CLOUD_PROVIDER": " "}])
def test_without_the_provider_setting_the_settings_are_the_aws_ones(extra: dict[str, str]) -> None:
    settings = load_settings("add", {**AWS, **extra})

    assert settings == load_settings("add", AWS)
    assert (settings.cloud_provider, settings.gcp) == ("aws", None)


def test_an_unknown_provider_stops_every_loader() -> None:
    env = {**AWS, "CLOUD_PROVIDER": "azure"}

    with pytest.raises(SettingsError, match="CLOUD_PROVIDER must be one of aws, gcp"):
        load_settings("add", env)
    with pytest.raises(SettingsError, match="CLOUD_PROVIDER"):
        load_ingest_settings(env)
    with pytest.raises(SettingsError, match="CLOUD_PROVIDER"):
        load_cloud_provider(env)


def test_the_google_settings_need_no_aws_value() -> None:
    settings = load_settings("add", FIRESTORE)

    assert (settings.cloud_provider, settings.data_store) == ("gcp", "firestore")
    assert settings.gcp == GcpSettings(
        project_id="example-project",
        firestore_database="history-test",
        cognito_issuer=ISSUER,
        cognito_client_id="exampleclientid",
    )
    assert settings.aws_region == settings.alerts_topic_arn == ""
    postgres = load_settings("add", POSTGRES)
    assert postgres.gcp is not None
    assert (postgres.db_host, postgres.gcp.db_user) == ("db.internal", "calc-database-user")


@pytest.mark.parametrize("missing", sorted(set(POSTGRES) - {"CLOUD_PROVIDER"}))
def test_a_missing_google_value_stops_the_start(missing: str) -> None:
    env = {k: v for k, v in POSTGRES.items() if k != missing}

    with pytest.raises(SettingsError, match=missing):
        load_settings("add", env)


@pytest.mark.parametrize(
    "issuer",
    [
        "http://cognito-idp.us-east-2.amazonaws.com/us-east-2_ExamplePool",
        "https://keys.example.test/us-east-2_ExamplePool",
        "https://cognito-idp.us-east-2.amazonaws.com.example.test/us-east-2_ExamplePool",
        ISSUER + "/",
    ],
)
def test_only_a_cognito_user_pool_is_accepted_as_issuer(issuer: str) -> None:
    with pytest.raises(SettingsError, match="COGNITO_ISSUER") as raised:
        load_settings("add", {**FIRESTORE, "COGNITO_ISSUER": issuer})

    assert issuer not in str(raised.value)


def test_stores_of_the_other_cloud_are_refused() -> None:
    with pytest.raises(SettingsError, match="DATA_STORE must be one of firestore, postgres"):
        load_settings("add", {**FIRESTORE, "DATA_STORE": "dynamodb"})
    with pytest.raises(SettingsError, match="DATA_STORE must be one of postgres, dynamodb"):
        load_settings("add", {**AWS, "DATA_STORE": "firestore"})


def test_the_google_history_needs_the_cursor_key_secret() -> None:
    with pytest.raises(SettingsError, match="CURSOR_KEY_SECRET_ID"):
        load_settings("history", FIRESTORE)

    settings = load_settings("history", {**FIRESTORE, "CURSOR_KEY_SECRET_ID": "cursor-test"})

    assert settings.gcp is not None
    assert settings.gcp.cursor_key_secret_id == "cursor-test"  # noqa: S105 - a name
    assert settings.cursor_key_secret_arn is None


def test_the_google_worker_needs_its_subscription_and_bucket_but_no_token_settings() -> None:
    settings = load_ingest_settings(INGEST)

    assert settings.gcp is not None
    assert (settings.gcp.ingest_subscription, settings.bucket) == ("ingest-test", "ingest-bucket")
    assert settings.queue_url == ""
    for name in ("INGEST_SUBSCRIPTION", "INGEST_BUCKET", "GCP_PROJECT_ID"):
        with pytest.raises(SettingsError, match=name):
            load_ingest_settings({k: v for k, v in INGEST.items() if k != name})
