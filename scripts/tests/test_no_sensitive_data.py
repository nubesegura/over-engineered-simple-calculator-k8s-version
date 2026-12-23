"""No sensitive data in the repository (spec 002, task I7.1; requirements 2.4, 2.5, 3.5, 4.2 and 7.3).

Scans every file that would be versioned (tracked files plus untracked files that are not ignored, minus the
never-versioned draft folder `scripts/diagrams/drawio/`), skipping binaries. A hit is reported as file, line and
pattern name only: the matched text is never printed, so a failure cannot leak the value it found.

Each pattern is also proven to fire on a planted example written to a temporary folder. The planted examples are
assembled from fragments so this file does not contain a match itself.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
NEVER_VERSIONED = "scripts/diagrams/drawio/"

# Values that look like an account id but are not one, each with its reason.
ALLOWED_ACCOUNT_LIKE = {
    "000000000000": "all-zero placeholder used by the chart render, CI and test fixtures",
    "000000000001": "all-zero placeholder, second distinct value in tests that need two accounts",
    "111122223333": "placeholder account id from the AWS documentation, used in test fixtures",
    "123456789012": "placeholder account id from the AWS documentation, used in test fixtures",
    "123456789013": "second placeholder, next to the documented one, for tests that need another account",
    "555555555555": "repeated-digit placeholder used in test fixtures",
    "033677994240": "Elastic Load Balancing log delivery account of us-east-2, published by AWS (not an owned account)",
    "123": "short bogus account field in a test of a malformed ARN",
}
# Identifiers that are obviously synthetic (Identity Center instance and user or group ids in test fixtures).
ALLOWED_IDENTIFIERS = {
    "00000000-0000-0000-0000-000000000000": "all-zero GUID placeholder",
    "00000000-0000-0000-0000-000000000001": "all-zero GUID placeholder, second value",
    "11111111-2222-3333-4444-555555555555": "counting-digits GUID placeholder",
    "99999999-2222-3333-4444-555555555555": "counting-digits GUID placeholder, other user",
    "12345678-1234-1234-1234-123456789abc": "keyboard-sequence GUID placeholder",
    "12345678-90ab-cdef-1234-567890abcdef": "keyboard-sequence GUID placeholder",
    "ssoins-0123456789abcdef": "sequence placeholder of an Identity Center instance id",
}
# Email domains the project uses on purpose, each with its reason.
ALLOWED_EMAIL_DOMAINS = {
    "unit.localdomain": "fictitious address of the mocked Terraform tests: the topic block refuses reserved domains",
    "example.com": "reserved documentation domain (RFC 2606)",
    "example.test": "reserved test domain (RFC 2606)",
    "example.invalid": "reserved invalid domain (RFC 2606)",
    "users.noreply.github.com": "GitHub noreply identity of the deploy workflows",
}
# (file, pattern) pairs where a file legitimately holds the pattern, each with its reason.
ALLOWED_IN_FILE: dict[tuple[str, str], str] = {
    (
        "scripts/tests/test_gitops_values.py",
        "credential-assignment",
    ): "secret names of fictitious fixtures (no value)",
    (
        ".github/workflows/ci.yml",
        "credential-assignment",
    ): "password of the throwaway database service of the CI job",
    (
        "scripts/tests/test_iac_inventory.py",
        "credential-assignment",
    ): "a secret name (not a value) in a fixture",
    (
        "scripts/tests/test_post_destroy.py",
        "credential-assignment",
    ): "a secret name (not a value) in a fixture",
    (
        "scripts/tests/test_loadtest.py",
        "credential-assignment",
    ): "fictitious token that the test looks for in the output",
    (
        "scripts/tests/test_release_record.py",
        "credential-assignment",
    ): "fictitious token that the test looks for in the output",
    (
        "src/rotation/tests/test_app.py",
        "credential-assignment",
    ): "fictitious token value in a fixture",
    (
        "src/backend/calculator_core/tests/unit/test_observability.py",
        "credential-assignment",
    ): "AWS documentation example token that the log redaction test must hide",
}

_DIGITS = r"[0-9]{12}"
# A sha256 digest and a 40-hex commit id are matched first (leftmost) so their 12-digit stretches are not reported.
_TWELVE_DIGITS = re.compile(
    rf"sha256:[0-9a-f]{{64}}|(?<![0-9A-Za-z])[0-9a-f]{{40}}(?![0-9A-Za-z])|(?<![0-9]){_DIGITS}(?![0-9])"
)
_ARN_WITH_ACCOUNT = re.compile(r"arn:aws[a-z-]*:[a-z0-9-]+:[a-z0-9-]*:([0-9][0-9A-Za-z-]*):")
_CONNECTIONS_URL = re.compile(r"(?i)https?://(?:git\.)?code(?:connections|star-connections)[^\s\"'<>]*")
_PRIVATE_KEY = re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY(?: BLOCK)?-----")
_TOKEN = re.compile(
    r"AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}"
)
# A secret-like key followed by a literal value: a quoted string, or an unquoted YAML/dotenv value. Template
# references (`${X}`, `{{ }}`, `!Ref`, `<x>`) and code expressions (a name or a call) do not match.
_CREDENTIAL_ASSIGNMENT = re.compile(
    r"(?i)(?<![A-Za-z])(?:password|passwd|secret|token|api[_-]?key)[\"']?\s*[:=]\s*"
    r"(?:[\"'][A-Za-z0-9/+_.=-]{16,}[\"']|[A-Za-z0-9/+_=-]{16,}(?![A-Za-z0-9/+_.=(-]))"
)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
_IDENTITY_CENTER = re.compile(
    r"\bssoins-[0-9a-f]{16}\b|\bd-[0-9a-f]{10}\b"
    r"|(?<![0-9A-Za-z-])(?:[0-9a-f]{10}-)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?![0-9A-Za-z-])"
)
# `accounts.<name>` (the Argo CD local-account keys) and the `api[K]ey` capability; a method call such as
# `accounts.get(` in Python code is not a key.
_ARGOCD_ACCOUNT = re.compile(r"\baccounts\.(?![A-Za-z_]+\()[A-Za-z0-9_.-]+|\bapi[K]ey\b")
_URL_PLACEHOLDER = re.compile(
    r"git-http/(?:[{$<]|(?:" + "|".join(ALLOWED_ACCOUNT_LIKE) + r")/)|code(?:star-)?connections\.\$"
)


def _is_allowed_email(match: re.Match[str]) -> bool:
    return match[1].lower() in ALLOWED_EMAIL_DOMAINS


def _is_allowed_twelve_digits(match: re.Match[str]) -> bool:
    token = match[0]
    return len(token) != 12 or token in ALLOWED_ACCOUNT_LIKE


def _is_allowed_arn_account(match: re.Match[str]) -> bool:
    return match[1] in ALLOWED_ACCOUNT_LIKE


def _is_allowed_url(match: re.Match[str]) -> bool:
    return _URL_PLACEHOLDER.search(match[0]) is not None


def _is_allowed_identifier(match: re.Match[str]) -> bool:
    return match[0] in ALLOWED_IDENTIFIERS


def _never_allowed(_match: re.Match[str]) -> bool:
    return False


PATTERNS: dict[str, tuple[re.Pattern[str], Callable[[re.Match[str]], bool]]] = {
    "twelve-digit-number": (_TWELVE_DIGITS, _is_allowed_twelve_digits),
    "arn-with-account": (_ARN_WITH_ACCOUNT, _is_allowed_arn_account),
    "codeconnections-url": (_CONNECTIONS_URL, _is_allowed_url),
    "private-key-header": (_PRIVATE_KEY, _never_allowed),
    "token": (_TOKEN, _never_allowed),
    "credential-assignment": (_CREDENTIAL_ASSIGNMENT, _never_allowed),
    "email-address": (_EMAIL, _is_allowed_email),
    "identity-center-identifier": (_IDENTITY_CENTER, _is_allowed_identifier),
    "argocd-local-account-or-api-key": (_ARGOCD_ACCOUNT, _never_allowed),
}


def _git(*args: str) -> list[str]:
    result = subprocess.run(["git", *args, "-z"], cwd=REPO, check=True, capture_output=True, timeout=60)
    return [name for name in result.stdout.decode("utf-8").split("\0") if name]


def versioned_files() -> list[Path]:
    names = set(_git("ls-files")) | set(_git("ls-files", "--others", "--exclude-standard"))
    return sorted(REPO / name for name in names if not name.startswith(NEVER_VERSIONED) and (REPO / name).is_file())


def _read_text(path: Path) -> str | None:
    data = path.read_bytes()
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def scan_text(text: str, relative: str = "") -> Iterator[tuple[int, str]]:
    """Yield (line number, pattern name) for every disallowed match."""
    for number, line in enumerate(text.splitlines(), start=1):
        for name, (pattern, allowed) in PATTERNS.items():
            if (relative, name) in ALLOWED_IN_FILE:
                continue
            for match in pattern.finditer(line):
                if not allowed(match):
                    yield number, name


def scan_files(paths: list[Path], root: Path) -> list[str]:
    hits: list[str] = []
    for path in paths:
        text = _read_text(path)
        if text is None:
            continue
        hits.extend(
            f"{path.relative_to(root).as_posix()}:{n}: {name}"
            for n, name in scan_text(text, path.relative_to(root).as_posix())
        )
    return hits


def test_versioned_files_hold_no_sensitive_data() -> None:
    files = versioned_files()
    assert files, "git returned no files"
    hits = scan_files(files, REPO)
    assert hits == [], "sensitive-data patterns found (values withheld):\n" + "\n".join(hits)


def test_drafts_folder_is_not_scanned() -> None:
    assert not [p for p in versioned_files() if p.relative_to(REPO).as_posix().startswith(NEVER_VERSIONED)]


def test_allowlists_have_a_reason_each() -> None:
    assert all(reason.strip() for reason in (*ALLOWED_ACCOUNT_LIKE.values(), *ALLOWED_EMAIL_DOMAINS.values()))


def _planted() -> dict[str, str]:
    return {
        "twelve-digit-number": "account " + "4" * 6 + "5" * 6,
        "arn-with-account": "arn:aws:iam::" + "7" * 12 + ":role/x",
        "codeconnections-url": "https://" + "codeconnections.us-east-2.amazonaws.com/git-http/abc/repo.git",
        "private-key-header": "-----BEGIN " + "RSA PRIVATE KEY-----",
        "token": "key: AKIA" + "ABCDEFGHIJKLMNOP",
        "credential-assignment": "pass" + "word: " + "Abcdef0123456789Zyx",
        "email-address": "owner@" + "corp.test",
        "identity-center-identifier": "ssoins-" + "fedcba9876543210",
        "argocd-local-account-or-api-key": "accounts." + "admin: login",
    }


def _planted_extra() -> list[tuple[str, str]]:
    return [
        ("identity-center-identifier", "store d-" + "0123456789"),
        (
            "identity-center-identifier",
            "user " + "a1b2c3d4-2222-3333" + "-4444-555555555555",
        ),
        (
            "identity-center-identifier",
            "user " + "0123456789-" + "a1b2c3d4-2222-3333" + "-4444-555555555555",
        ),
        ("argocd-local-account-or-api-key", "capabilities: api" + "Key"),
        ("token", "ghp_" + "A" * 36),
        ("arn-with-account", "arn:aws:iam::" + "1234567890" + "14" + ":role/x"),
    ]


@pytest.mark.parametrize("name", sorted(PATTERNS))
def test_each_pattern_fails_on_a_planted_example(name: str, tmp_path: Path) -> None:
    planted = tmp_path / "planted.txt"
    planted.write_text(_planted()[name] + "\n", encoding="utf-8")
    hits = scan_files([planted], tmp_path)
    assert any(hit.endswith(f": {name}") for hit in hits)


@pytest.mark.parametrize(("name", "line"), _planted_extra())
def test_pattern_variants_fail_on_planted_examples(name: str, line: str, tmp_path: Path) -> None:
    planted = tmp_path / "planted.txt"
    planted.write_text(line + "\n", encoding="utf-8")
    assert any(hit.endswith(f": {name}") for hit in scan_files([planted], tmp_path))


@pytest.mark.parametrize(
    "line",
    [
        "account 123456789012 is the placeholder",
        "arn:aws:iam::123456789012:role/x",
        "arn:aws:iam::<account>:role/x",
        "arn:aws:iam::${AWS::AccountId}:role/x",
        "arn:aws:s3:::bucket",
        "image: sha256:" + "a" * 64,
        "ci-bot@example.com",
        "1+calculator-deploy@users.noreply.github.com",
        "password: ${PASSWORD}",
    ],
)
def test_allowed_forms_are_not_reported(line: str, tmp_path: Path) -> None:
    planted = tmp_path / "allowed.txt"
    planted.write_text(line + "\n", encoding="utf-8")
    assert scan_files([planted], tmp_path) == []


def test_binary_files_are_skipped(tmp_path: Path) -> None:
    binary = tmp_path / "blob.bin"
    binary.write_bytes(b"\0" + ("4" * 6 + "5" * 6).encode())
    assert scan_files([binary], tmp_path) == []
