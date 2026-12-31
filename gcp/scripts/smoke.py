#!/usr/bin/env python3
"""Checks the public entrance of the calculator on Google Cloud. Standard library, gcloud and curl only.

    smoke.py check   --bucket CONTRACTS --files BUCKET     401 without a token; with SMOKE_ID_TOKEN (an ID token of a
                                                           temporary user): history, the four operations and one CSV row
    smoke.py gone    --bucket CONTRACTS                    waits until the entrance does not serve the calculator

The logs are public: host, address and token are never printed. Without a token, "check" says what stays unproven.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import smoke_jwt  # noqa: E402 - the script of the AWS version, used as it is
from preflight import PreflightError, gcloud, read_document  # noqa: E402

HISTORY = "/api/v1/history"
OPERATIONS = {"add": 10.5, "sub": 5.5, "mul": 20.0, "div": 3.2}  # of 8 and 2.5
NO_ROUTE = "404"  # what the entrance answers for a host without routes
TLS_REFUSED = 35  # exit status of curl: the handshake failed, as it does for a host without an active certificate
TO_HTTPS = "301"  # what the entrance answers on port 80, whatever the certificate
NO_ROUTE_IN_A_ROW = 3
# Some 5 minutes: a refused handshake says nothing about the release, which needs time to be switched off
TLS_REFUSED_IN_A_ROW = 20


def entrance(bucket: str) -> tuple[str, str]:
    document = read_document(bucket, "platform/apps/calculator.json")
    host, address = document.get("hostname"), document.get("ipAddress")
    if not isinstance(host, str) or not isinstance(address, str) or not host or not address:
        raise PreflightError("platform/apps/calculator.json has no hostname or ipAddress")
    return host, address


def call(url: str, token: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
    """Status and JSON of a request; 0 without an answer. A redirect is not followed: the token would travel with it."""
    data = None if body is None else json.dumps(body).encode()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    request = urllib.request.Request(url, data=data, headers=headers)  # noqa: S310 - https is fixed by the caller
    try:
        with urllib.request.build_opener(smoke_jwt._NoRedirect).open(request, timeout=15) as response:
            return int(response.status), json.load(response)
    except urllib.error.HTTPError as error:
        error.close()
        return int(error.code), None
    except (OSError, ValueError):  # fmt: skip
        return 0, None


def check_operations(base: str, token: str) -> bool:
    passed = True
    for operation, expected in OPERATIONS.items():
        status, answer = call(f"{base}/api/v1/{operation}", token, {"a": 8, "b": 2.5})
        result = answer.get("result") if isinstance(answer, dict) else None
        ok = status == 200 and result is not None and float(result) == expected
        print(f"{'PASS' if ok else 'FAIL'}  {operation}: status {status}")
        passed = passed and ok
    return passed


def check_file(base: str, token: str, files: str, attempts: int = 30, wait: float = 10.0) -> bool:
    """Uploads one CSV file and waits until its row, known by its time, is in the history."""
    moment = datetime.now(UTC).replace(microsecond=0)
    name = f"smoke-{moment:%Y%m%d}-{moment:%H%M%S}.csv"
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / name
        row = f"add,8,2.5,{moment:%Y-%m-%dT%H:%M:%SZ}"
        path.write_text(f"operation,operand_a,operand_b,occurred_at\n{row}\n", encoding="utf-8")
        gcloud("storage", "cp", str(path), f"gs://{files}/incoming/{name}")
    for _ in range(attempts):
        _, page = call(base + HISTORY, token)
        items = page.get("items", []) if isinstance(page, dict) else []
        if any(item.get("operation") == "add" and item.get("occurred_at") == moment.isoformat() for item in items):
            print("PASS  file: its row is in the history")
            return True
        time.sleep(wait)
    print("FAIL  file: its row did not reach the history")
    return False


def check(bucket: str, files: str, token: str, attempts: int = 60, wait: float = 15.0) -> int:
    """Argo CD needs some minutes to create the route."""
    base = f"https://{entrance(bucket)[0]}"
    status = None
    for _ in range(attempts):
        status = smoke_jwt.fetch(base + HISTORY, None, 10)
        if status == 401:
            break
        time.sleep(wait)
    if status == 401:
        print("::warning::the answers do not prove which release gave them: look at the new pods (see the runbook)")
    if status != 401 or not token:
        print(f"{'PASS' if status == 401 else 'FAIL'}  without a token: status {status}")
        print("::warning::the operations, the history and the file are NOT proven (they need SMOKE_ID_TOKEN)")
        return 0 if status == 401 else 1
    if smoke_jwt.run(base, HISTORY, token, retries=5, wait=15, timeout=10, out=sys.stdout):
        return 1
    operations = check_operations(base, token)
    return 0 if check_file(base, token, files) and operations else 1


def probe(scheme: str, host: str, address: str) -> tuple[int, str]:
    """Exit status of curl and HTTP code of the history at that address; 000 without an answer."""
    port = 443 if scheme == "https" else 80
    command = ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "-m", "10"]
    command += ["--resolve", f"{host}:{port}:{address}", f"{scheme}://{host}{HISTORY}"]
    done = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603
    return done.returncode, done.stdout


def gone(bucket: str, attempts: int = 60, wait: float = 15.0) -> int:
    """The address comes from the contract, so a missing DNS record does not look like a removed entrance.

    Not served means, in a row, either no route (404 over HTTPS, 3 times) or a TLS handshake that is refused while
    port 80 of the same address redirects (20 times), as without an active certificate. The calculator has its route
    only on HTTPS. The deployment account cannot read the state of the certificate or of the route.
    """
    host, address = entrance(bucket)
    in_a_row, code, proof = 0, "", ""
    for _ in range(attempts):
        status, code = probe("https", host, address)
        previous, proof, needed = proof, "", 0
        if code == NO_ROUTE:
            proof, needed = "The entrance has no route of the calculator.", NO_ROUTE_IN_A_ROW
        elif status == TLS_REFUSED and probe("http", host, address)[1] == TO_HTTPS:
            proof, needed = "The entrance refuses the TLS handshake, so it does not serve it.", TLS_REFUSED_IN_A_ROW
        in_a_row = (in_a_row + 1 if proof == previous else 1) if proof else 0
        if proof and in_a_row == needed:
            print(proof)
            return 0
        time.sleep(wait)
    print(f"::error::the entrance still answers {code} (000 = no connection), so nothing was removed", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Public entrance of the calculator on Google Cloud")
    parser.add_argument("command", choices=("check", "gone"))
    parser.add_argument("--bucket", required=True, help="bucket of the contracts")
    parser.add_argument("--files", default="", help="bucket of the CSV files (check)")
    args = parser.parse_args(argv)
    try:
        if args.command == "gone":
            return gone(args.bucket)
        return check(args.bucket, args.files, os.environ.get("SMOKE_ID_TOKEN", "").strip())
    except PreflightError as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
