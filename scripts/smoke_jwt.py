#!/usr/bin/env python3
"""Smoke check of the load balancer `jwt-validation` of the calculator entrance (spec 003, M4.4 and M7.2).

Two expectations on one protected route (the Ingress calculator-b-api validates a token on every route):

1. a request WITHOUT a token gets 401 from the load balancer (the application never sees it);
2. a request WITH a valid token gets 200 from the application.

The token (an ID token of the user pool: the listener requires token_use=id) is read from an environment variable and
sent only in the Authorization header. It is never printed, logged or written, and the messages carry status codes only.
A load balancer that is still registering targets answers 502, 503 or 504 or refuses the connection; those answers are
retried a bounded number of times, every other answer is final.

Usage: SMOKE_ID_TOKEN=<token> python smoke_jwt.py --base-url https://<entrance-host> [--path /api/v1/history]
       [--token-env SMOKE_ID_TOKEN] [--retries 10] [--wait 15] [--timeout 10]
The base URL can also come from SMOKE_BASE_URL. Exit code 0 only when both expectations hold; 1 when one fails;
2 for a usage error (missing or invalid input). Standard library only.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import IO

RETRYABLE = frozenset({502, 503, 504})
EXPECTED_WITHOUT_TOKEN = 401
EXPECTED_WITH_TOKEN = 200
DEFAULT_TOKEN_ENV = "SMOKE_ID_TOKEN"  # noqa: S105 (the name of a variable, not a secret)
DEFAULT_PATH = "/api/v1/history"
JWT_SHAPE = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an answer to report, not one to follow (the token must not travel to another host)."""

    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        return None


def fetch(url: str, token: str | None, timeout: float) -> int | None:
    """GET the url and return the status code; None when the connection failed or timed out."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    request = urllib.request.Request(url, headers=headers, method="GET")  # noqa: S310 (https is enforced)
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            return int(response.status)
    except urllib.error.HTTPError as exc:
        exc.close()
        return int(exc.code)
    except OSError:
        return None


def observe(
    url: str,
    token: str | None,
    *,
    retries: int,
    wait: float,
    timeout: float,
    fetcher: Callable[[str, str | None, float], int | None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int | None:
    """Return the final status (None when the load balancer never answered) after at most `retries` attempts."""
    fetch_status = fetcher or fetch
    status: int | None = None
    for attempt in range(retries):
        status = fetch_status(url, token, timeout)
        if status is not None and status not in RETRYABLE:
            return status
        if attempt < retries - 1:
            sleep(wait)
    return status


def _describe(status: int | None) -> str:
    return "no answer (connection failed or timed out)" if status is None else f"status {status}"


def run(
    base_url: str,
    path: str,
    token: str,
    *,
    retries: int,
    wait: float,
    timeout: float,
    out: IO[str],
    fetcher: Callable[[str, str | None, float], int | None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    url = base_url.rstrip("/") + path
    checks = (
        ("without a token", None, EXPECTED_WITHOUT_TOKEN, "the load balancer must refuse it"),
        ("with a valid token", token, EXPECTED_WITH_TOKEN, "the application must answer"),
    )
    failed = False
    for label, secret, expected, reason in checks:
        status = observe(url, secret, retries=retries, wait=wait, timeout=timeout, fetcher=fetcher, sleep=sleep)
        if status == expected:
            print(f"PASS  {label}: {path} answered {status}", file=out)
        else:
            failed = True
            print(f"FAIL  {label}: {path} expected {expected} ({reason}), got {_describe(status)}", file=out)
    return 1 if failed else 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Smoke check of the ALB jwt-validation (401 without token, 200 with)")
    parser.add_argument("--base-url", default=os.environ.get("SMOKE_BASE_URL", ""), help="https://<entrance-host>")
    parser.add_argument("--path", default=DEFAULT_PATH, help="a route of the Ingress calculator-b-api")
    parser.add_argument("--token-env", default=DEFAULT_TOKEN_ENV, help="name of the variable holding the ID token")
    parser.add_argument("--retries", type=int, default=10, help="attempts per expectation (502, 503, 504, no answer)")
    parser.add_argument("--wait", type=float, default=15.0, help="seconds between attempts")
    parser.add_argument("--timeout", type=float, default=10.0, help="seconds per request")
    return parser


def _usage_error(args: argparse.Namespace, token: str) -> str | None:
    parsed = urllib.parse.urlsplit(args.base_url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.query or parsed.fragment or parsed.username:
        return "the base URL must be https://<host> (argument --base-url or variable SMOKE_BASE_URL)"
    if not args.path.startswith("/"):
        return "the path must start with /"
    if not 1 <= args.retries <= 60 or not 0 <= args.wait <= 120 or not 0 < args.timeout <= 60:
        return "retries must be 1..60, wait 0..120 and timeout 1..60 seconds"
    if not token:
        return f"the variable {args.token_env} is empty or not set"
    if not JWT_SHAPE.fullmatch(token):
        return f"the variable {args.token_env} does not hold a token of three base64url segments joined by dots"
    return None


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    token = os.environ.get(args.token_env, "").strip()
    problem = _usage_error(args, token)
    if problem:
        print(f"error: {problem}", file=sys.stderr)
        return 2
    return run(
        args.base_url, args.path, token, retries=args.retries, wait=args.wait, timeout=args.timeout, out=sys.stdout
    )


if __name__ == "__main__":
    sys.exit(main())
