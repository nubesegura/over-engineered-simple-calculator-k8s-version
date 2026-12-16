"""Redaction filter for printed state (spec 002, I4.1, security review L2, design 8.5).

Every script that prints cluster, Argo CD, CloudFormation or CodeBuild state passes it through this filter, as a
function (`redact`) or as a command (`... | python scripts/redaction.py`). It replaces, with fixed markers:

- a CodeConnections repository address (its path carries the account id) with `<repository-url>`;
- every ARN: the account field with `<account>` and the resource name with `<name>`, keeping the partition, service,
  Region and resource type, so a line stays readable (`arn:aws:iam::<account>:role/<name>`);
- any other run of exactly 12 digits with `<account>`.

Standard library only.
"""

from __future__ import annotations

import re
import sys

ACCOUNT_MARKER = "<account>"
NAME_MARKER = "<name>"
URL_MARKER = "<repository-url>"

_REPOSITORY_URL = re.compile(
    r"https?://(?:git\.)?code(?:connections|star-connections)[^\s\"'<>,;)\]]*[^\s\"'<>,;)\]:.]"
)
_ARN = re.compile(
    r"arn:(?P<partition>aws[a-z-]*):(?P<service>[a-z0-9-]+):(?P<region>[a-z0-9-]*):(?P<account>[A-Za-z0-9-]*):"
    r"(?P<resource>[^\s\"'<>,;)\]]+)"
)
# Exactly 12 digits, even next to letters (`role123456789012`, `%2F123456789012%2F`). A sha256 digest and a 40-hex
# commit id are matched first (leftmost) and kept as they are, because they can contain a 12-digit stretch.
_PROTECTED_OR_ID = re.compile(
    r"sha256:[0-9a-f]{64}|(?<![0-9A-Za-z])[0-9a-f]{40}(?![0-9A-Za-z])|(?<![0-9])[0-9]{12}(?![0-9])"
)
_ACCOUNT_IN_ARN = re.compile(r"[0-9]{12}")
_TYPE_END = re.compile(r"[/:]")


def _arn_replacement(match: re.Match[str]) -> str:
    resource = match["resource"]
    account = match["account"]
    kind = _TYPE_END.search(resource) if account else None
    masked = NAME_MARKER if kind is None else f"{resource[: kind.end()]}{NAME_MARKER}"
    shown_account = ACCOUNT_MARKER if _ACCOUNT_IN_ARN.fullmatch(account) else account
    return f"arn:{match['partition']}:{match['service']}:{match['region']}:{shown_account}:{masked}"


def _id_replacement(match: re.Match[str]) -> str:
    token = match[0]
    return ACCOUNT_MARKER if len(token) == 12 else token


def redact(text: str) -> str:
    """Return the text with repository URLs, ARNs and 12-digit ids replaced by markers."""
    text = _REPOSITORY_URL.sub(URL_MARKER, text)
    text = _ARN.sub(_arn_replacement, text)
    return _PROTECTED_OR_ID.sub(_id_replacement, text)


def main() -> int:
    for line in sys.stdin:
        sys.stdout.write(redact(line))
    return 0


if __name__ == "__main__":
    sys.exit(main())
