"""CI check: refuse SQL in the migrations that cannot run, or be retried safely, inside one transaction.

The migrate Job applies each file in a single transaction under an advisory lock. Statements such as
CREATE INDEX CONCURRENTLY or an explicit COMMIT break that model. Comments, quoted strings, quoted identifiers
and dollar-quoted bodies are ignored. The forbidden list is not exhaustive: it covers the statements that
PostgreSQL refuses inside a transaction block or that end the transaction. ALTER TYPE ... ADD VALUE is allowed
(PostgreSQL 12 and later accept it inside a transaction). END is matched only at the start of a statement, so
CASE ... END passes.

Known masking limits, all in the fail-safe direction (a false finding, never a missed one): a dollar-quoted body is
ignored as a whole, and an identifier that spells a forbidden word, such as a column named cluster, is reported.

    python scripts/check_migrations_sql.py [migrations-folder]

Exit 0 with a one-line summary, 1 naming file and line of each finding. Standard library only.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple

DEFAULT_FOLDER = Path(__file__).resolve().parents[1] / "src" / "backend" / "migrations"

FORBIDDEN = re.compile(
    r"\b(CONCURRENTLY|VACUUM|ALTER\s+SYSTEM|CREATE\s+DATABASE|DROP\s+DATABASE|CREATE\s+TABLESPACE"
    r"|DROP\s+TABLESPACE|CREATE\s+SUBSCRIPTION|DROP\s+SUBSCRIPTION|CLUSTER|REINDEX\s+(?:DATABASE|SYSTEM)"
    r"|BEGIN|COMMIT|ROLLBACK|ABORT|SAVEPOINT|START\s+TRANSACTION|PREPARE\s+TRANSACTION)\b"
    r"|(?:\A|(?<=;))\s*(END)(?:\s+(?:WORK|TRANSACTION))?(?:\s+AND\s+(?:NO\s+)?CHAIN)?\s*(?:;|\Z)",
    re.IGNORECASE,
)
# Tokens that hide their content: comments, strings, quoted identifiers, dollar-quoted bodies.
MASKED = re.compile(
    r"--[^\n]*|/\*.*?\*/|'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|(?<![\w$])(\$(?:[A-Za-z_]\w*)?\$).*?\1",
    re.DOTALL,
)


class Finding(NamedTuple):
    file: str
    line: int
    statement: str


def _blank(match: re.Match[str]) -> str:
    """Replace a masked token by spaces, keeping its newlines so line numbers stay right."""
    return re.sub(r"[^\n]", " ", match.group(0))


def scan_text(name: str, text: str) -> list[Finding]:
    visible = MASKED.sub(_blank, text)
    findings = []
    for match in FORBIDDEN.finditer(visible):
        group = 1 if match.group(1) else 2
        line = visible.count("\n", 0, match.start(group)) + 1
        findings.append(Finding(name, line, " ".join(match.group(group).upper().split())))
    return findings


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    folder = Path(args[0]) if args else DEFAULT_FOLDER
    files = sorted(folder.glob("*.sql"))
    if not files:
        print(f"No migration found in {folder}", file=sys.stderr)
        return 1
    findings = [finding for path in files for finding in scan_text(path.name, path.read_text(encoding="utf-8"))]
    for finding in findings:
        print(f"{finding.file}:{finding.line}: {finding.statement} cannot run inside a transaction", file=sys.stderr)
    if findings:
        return 1
    print(f"{len(files)} migration files checked: no statement that breaks the one-transaction-per-file model")
    return 0


if __name__ == "__main__":
    sys.exit(main())
