"""Static checks of the Google Cloud image definition."""

import re
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[3]
AWS_SDK = re.compile(r"^(boto3|botocore|s3transfer|aws[a-z0-9_-]*)\b", re.IGNORECASE | re.MULTILINE)
SECRET_WORDS = re.compile(r"password|secret|token|credential", re.IGNORECASE)


@pytest.fixture
def lines() -> list[str]:
    """Instructions only, with the continued lines joined."""
    text = (BACKEND / "Dockerfile.gcp").read_text(encoding="utf-8").replace("\\\n", " ")
    return [line.strip() for line in text.splitlines() if line.strip() and line[0] != "#"]


def test_the_base_image_is_the_pinned_one_of_the_aws_image(lines: list[str]) -> None:
    [base] = [line for line in lines if line.startswith("ARG PYTHON_IMAGE=")]

    assert re.search(r":(?!latest)[^@]+@sha256:[0-9a-f]{64}$", base)
    assert base in (BACKEND / "Dockerfile").read_text(encoding="utf-8").splitlines()
    stages = [line for line in lines if line.startswith("FROM ")]
    assert all("--platform=linux/arm64 ${PYTHON_IMAGE}" in line for line in stages)


def test_the_image_runs_as_the_non_root_user_of_the_chart(lines: list[str]) -> None:
    assert [line for line in lines if line.startswith("USER ")] == ["USER 10001:10001"]
    assert 'ENTRYPOINT ["calculator"]' in lines
    assert not any(line.startswith("CMD") for line in lines)


def test_only_the_google_requirements_are_installed(lines: list[str]) -> None:
    text = "\n".join(lines)

    assert set(re.findall(r"requirements[\w-]*\.txt", text)) == {"requirements-gcp.txt"}
    requirements = BACKEND / "calculator_core" / "requirements-gcp.txt"
    assert not AWS_SDK.search(requirements.read_text(encoding="utf-8"))


def test_the_only_download_is_the_google_ca_file_with_its_checksum(lines: list[str]) -> None:
    [download] = [line for line in lines if line.startswith("ADD ")]

    assert re.search(r"--checksum=sha256:[0-9a-f]{64} ", download)
    assert "--chown=root:root --chmod=0444" in download
    assert "https://storage.googleapis.com/cloudsql-ca-bundles/us-central1.pem" in download
    assert download.endswith(" /app/db-trust-bundle.pem")
    assert not re.search(r"\b(curl|wget)\b", "\n".join(lines))


def test_it_holds_the_shared_table_definition_and_the_google_migrations(lines: list[str]) -> None:
    assert "COPY --chown=root:root --chmod=a+rX migrations /app/migrations" in lines
    assert "COPY --chown=root:root --chmod=a+rX migrations-gcp /app/migrations-gcp" in lines
    environment = next(line for line in lines if "MIGRATIONS_DIRECTORY" in line)
    assert " MIGRATIONS_DIRECTORY=/app/migrations " in environment
    assert environment.endswith(" GCP_MIGRATIONS_DIRECTORY=/app/migrations-gcp")
    assert (BACKEND / "migrations" / "0001_create_calculations.sql").is_file()


def test_no_secret_enters_a_layer(lines: list[str]) -> None:
    settings = [line for line in lines if line.startswith(("ENV", "ARG"))]

    assert not any(SECRET_WORDS.search(line) for line in settings)
