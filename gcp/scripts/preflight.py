#!/usr/bin/env python3
"""Checks that stop a Google Cloud run before it changes anything. Standard library and gcloud only.

    preflight.py config    --env dev                the environment uses the data store that belongs to it
    preflight.py contract  --env dev --bucket B     the published contracts exist and are for this environment
    preflight.py published --env dev --bucket B     the values of this calculator, as step outputs
    preflight.py scan --image REPOSITORY@DIGEST --project P [--accept NAME,NAME]   the scan of the image

Values are never printed: an error names the document, the key or the finding.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ENVIRONMENTS = Path(__file__).resolve().parents[1] / "terraform" / "environments"
STORES = {"dev": "firestore", "prod": "postgres"}
STORE_UNITS = {"firestore": "history", "postgres": "database"}
CONTRACT_MAJOR = "1"
CONTEXT = "oecalc"
VALUES = "apps/calculator/gitops-values.json"
OUTPUTS = {"image_repository": "image.repository", "ingest_bucket": "ingest.bucketName"}
API = "https://containeranalysis.googleapis.com/v1/projects"
BLOCKING = {"CRITICAL", "HIGH"}
SCANNED = {"FINISHED_SUCCESS", "COMPLETE"}
NOT_SCANNED = {"FINISHED_FAILED", "FINISHED_UNSUPPORTED"}
Doc = dict[str, Any]


class PreflightError(Exception):
    """The run must stop; the message is safe to show."""


def check_config(env: str, environments: Path = ENVIRONMENTS) -> None:
    text = (environments / env / "env.hcl").read_text(encoding="utf-8")
    found = re.findall(r'^\s*data_store\s*=\s*"(\w+)"', text, re.MULTILINE)
    expected = STORES[env]
    if found != [expected]:
        raise PreflightError(f"{env} must use the data store {expected}")
    for store, unit in STORE_UNITS.items():
        if (environments / env / unit).is_dir() != (store == expected):
            raise PreflightError(f"{env} must have only the unit of its data store, {STORE_UNITS[expected]}")


def gcloud(*args: str) -> str:
    done = subprocess.run(["gcloud", *args], capture_output=True, text=True, check=False)  # noqa: S603, S607
    if done.returncode != 0:
        raise PreflightError(f"gcloud {' '.join(args[:2])} failed")
    return done.stdout


def read_document(bucket: str, name: str) -> Doc:
    try:
        document = json.loads(gcloud("storage", "cat", f"gs://{bucket}/{name}"))
    except (PreflightError, json.JSONDecodeError):  # fmt: skip
        raise PreflightError(f"{name} is missing, not readable or not JSON") from None
    if not isinstance(document, dict):
        raise PreflightError(f"{name} is not an object")
    return document


def check_contract(env: str, bucket: str) -> None:
    for name in ("baseline/contract.json", "platform/contract.json"):
        document = read_document(bucket, name)
        if str(document.get("contractVersion", "")).split(".")[0] != CONTRACT_MAJOR:
            raise PreflightError(f"{name}: the major version is not {CONTRACT_MAJOR}")
        if document.get("envType") != env:
            raise PreflightError(f"{name} belongs to another environment")
    if read_document(bucket, "platform/apps/calculator.json").get("context") != CONTEXT:
        raise PreflightError("platform/apps/calculator.json was registered with another context")


def published(env: str, bucket: str) -> dict[str, str]:
    values = read_document(bucket, VALUES)
    if values.get("app.dataStore") != STORES[env]:
        raise PreflightError(f"{VALUES} holds another data store")
    missing = [key for key in OUTPUTS.values() if not re.fullmatch(r"[a-z0-9./-]+", str(values.get(key, "")))]
    if missing:
        raise PreflightError(f"{VALUES} has no valid value for {', '.join(missing)}")
    return {name: str(values[key]) for name, key in OUTPUTS.items()}


def occurrences(project: str, image: str, token: str) -> list[Doc]:
    """Every record of the scan of that image, all pages."""
    found: list[Doc] = []
    page = ""
    while True:
        query = urllib.parse.urlencode(
            {"filter": f'resourceUrl="https://{image}"', "pageSize": "1000", "pageToken": page}
        )
        request = urllib.request.Request(  # noqa: S310 - fixed https address
            f"{API}/{project}/occurrences?{query}", headers={"Authorization": f"Bearer {token}"}
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
                answer = json.load(response)
        except urllib.error.HTTPError as error:
            raise PreflightError(f"the scan result could not be read (HTTP {error.code})") from None
        except OSError:
            raise PreflightError("the scan result could not be read (no answer)") from None
        found += answer.get("occurrences", [])
        page = answer.get("nextPageToken", "")
        if not page:
            return found


def blocking_findings(records: list[Doc]) -> dict[str, str]:
    """Critical and high findings that have a fix: name and severity."""
    found: dict[str, str] = {}
    for record in records:
        detail = record.get("vulnerability") or {}
        severities = {str(detail.get(field)) for field in ("effectiveSeverity", "severity")} & BLOCKING
        if severities and detail.get("fixAvailable"):
            name = str(detail.get("shortDescription") or record.get("noteName", "unknown").split("/")[-1])
            found[name] = min(severities)  # CRITICAL before HIGH
    return found


def check_scan(image: str, project: str, accepted: set[str], attempts: int = 40, wait: float = 15.0) -> list[str]:
    """Waits for the scan; a serious finding stops the release unless the owner named it. Returns the accepted ones."""
    if not re.fullmatch(r"[a-z0-9./-]+@sha256:[0-9a-f]{64}", image):
        raise PreflightError("the image must be given by its digest")
    token = gcloud("auth", "print-access-token").strip()
    for attempt in range(attempts):
        records = occurrences(project, image, token)
        states = {(record.get("discovery") or {}).get("analysisStatus") for record in records}
        if states & NOT_SCANNED:
            raise PreflightError("the image could not be scanned")
        if states & SCANNED:
            findings = blocking_findings(records)
            blocked = sorted(f"{name} ({severity})" for name, severity in findings.items() if name not in accepted)
            if blocked:
                raise PreflightError(f"serious findings with a fix: {', '.join(blocked)}")
            return sorted(findings)
        if attempt < attempts - 1:
            time.sleep(wait)
    raise PreflightError("the scan did not finish in time; run the release again")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Checks before a Google Cloud run")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("config", "contract", "published"):
        command = commands.add_parser(name)
        command.add_argument("--env", choices=sorted(STORES), required=True)
        if name != "config":
            command.add_argument("--bucket", required=True)
    scan = commands.add_parser("scan")
    scan.add_argument("--image", required=True)
    scan.add_argument("--project", required=True)
    scan.add_argument("--accept", default="", help="findings that the owner accepts, separated by commas")
    args = parser.parse_args(argv)
    try:
        if args.command == "config":
            check_config(args.env)
        elif args.command == "contract":
            check_contract(args.env, args.bucket)
        elif args.command == "published":
            lines = [f"{name}={value}\n" for name, value in published(args.env, args.bucket).items()]
            with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
                output.writelines(lines)
        else:
            accepted = check_scan(args.image, args.project, {name.strip() for name in args.accept.split(",")} - {""})
            print(f"accepted by the owner: {', '.join(accepted) or 'none'}")
    except PreflightError as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1
    print(f"{args.command}: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
