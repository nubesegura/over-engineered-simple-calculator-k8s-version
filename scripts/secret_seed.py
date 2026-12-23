#!/usr/bin/env python3
"""Write the first value of a secret on the Terraform path, only when no version has AWSCURRENT (spec 004).

    python scripts/secret_seed.py --secret-id NAME --key password --length 32 [--field name=value ...]

Terraform creates the two secrets without a value and never manages one. The random part comes from Secrets Manager and
travels in the request body only: it is never an argument, a file or output. With a current value nothing is written,
so a rotated password is never overwritten. Exit codes: 0 written or already set, 1 refused or failed, 2 usage.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from collections.abc import Sequence
from typing import Any


class SeedError(Exception):
    """A refusal with a message that is safe to print."""


def has_current_value(client: Any, secret_id: str) -> tuple[bool, str]:
    """(a version holds AWSCURRENT, ARN) from the description; the value is never read."""
    secret = client.describe_secret(SecretId=secret_id)
    if secret.get("DeletedDate"):
        raise SeedError("the secret is scheduled for deletion")
    versions = secret.get("VersionIdsToStages") or {}
    return any("AWSCURRENT" in stages for stages in versions.values()), str(secret["ARN"])


def seed(client: Any, secret_id: str, key: str, length: int, fields: dict[str, str]) -> str:
    present, arn = has_current_value(client, secret_id)
    if present:
        return "The secret already has a current value; nothing written."
    random = client.get_random_password(PasswordLength=length, ExcludePunctuation=True)["RandomPassword"]
    # One token per secret, so a concurrent run with another value is refused; the ARN suffix changes when a secret is
    # deleted and created again with the same name.
    token = str(uuid.uuid5(uuid.NAMESPACE_URL, f"first-value:{arn}"))
    try:
        client.put_secret_value(
            SecretId=secret_id, SecretString=json.dumps({**fields, key: random}), ClientRequestToken=token
        )
    except Exception as error:
        if _code(error) != "ResourceExistsException" or not has_current_value(client, secret_id)[0]:
            raise
        return "The secret got a current value meanwhile; nothing written."
    return "First value written to the secret."


def _code(error: Exception) -> str:
    """The AWS error code only: a message can carry ARNs or the request."""
    response = getattr(error, "response", None)
    code = response.get("Error", {}).get("Code") if isinstance(response, dict) else None
    return str(code or type(error).__name__)


def _field(text: str) -> tuple[str, str]:
    name, separator, value = text.partition("=")
    if not name or not separator or not value:
        raise argparse.ArgumentTypeError("a field is name=value")
    return name, value


def make_client() -> Any:
    import boto3  # imported here: the logic above is tested with a fake

    return boto3.client("secretsmanager", region_name=os.environ.get("AWS_REGION") or "us-east-2")


def main(argv: Sequence[str] | None = None, client: Any = None) -> int:
    parser = argparse.ArgumentParser(description="Write the first value of a secret.")
    parser.add_argument("--secret-id", required=True)
    parser.add_argument("--key", required=True, help="JSON key that receives the random value")
    parser.add_argument("--length", required=True, type=int, choices=range(32, 65), metavar="32..64")
    parser.add_argument("--field", action="append", default=[], type=_field, help="fixed name=value of the JSON")
    args = parser.parse_args(argv)
    try:
        print(seed(client or make_client(), args.secret_id, args.key, args.length, dict(args.field)))
    except SeedError as error:
        print(f"::error::{error}; nothing written.")
        return 1
    except Exception as error:  # any SDK failure
        print(f"::error::Secrets Manager call failed ({_code(error)}).")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
