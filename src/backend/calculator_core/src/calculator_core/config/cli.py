"""Console entrypoint `calculator <command>`: one image, one command per workload.

Entrypoints are imported when their command runs: each image holds the libraries of one cloud.
"""

import importlib
import os
import sys
from collections.abc import Sequence

from calculator_core.config.settings import (
    GCP_PROVIDER,
    INGEST_WORKLOAD,
    WORKLOADS,
    SettingsError,
    load_cloud_provider,
)

MIGRATE = "migrate"
COMMANDS = (*WORKLOADS, INGEST_WORKLOAD, MIGRATE)


def run_http_service(workload: str) -> None:
    from calculator_core.config.http_service import run_http_service as start

    start(workload)


def run_ingest_worker() -> int:
    from calculator_core.config.ingest_worker import run_ingest_worker as start

    return start()


def run_migrate() -> int:
    try:
        provider = load_cloud_provider(os.environ)
    except SettingsError as error:
        sys.stderr.write(f"{error}\n")
        return 1
    name = "gcp_migrate_job" if provider == GCP_PROVIDER else "migrate_job"
    exit_code: int = importlib.import_module(f"calculator_core.config.{name}").run_migrate()
    return exit_code


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        return _usage()
    command = args[0]
    if command == MIGRATE:
        return run_migrate()
    if command == INGEST_WORKLOAD:
        return run_ingest_worker()
    if command not in WORKLOADS:
        return _usage()
    try:
        run_http_service(command)
    except SettingsError as error:
        sys.stderr.write(f"{error}\n")
        return 1
    return 0


def _usage() -> int:
    sys.stderr.write(f"Usage: calculator <{'|'.join(COMMANDS)}>\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
