"""Check that every Terraform and Terragrunt source is a shared block at a recorded release, or a local component.

A block is pinned with ?ref=vX.Y.Z and the commit of that tag must equal the one in block-pins.txt, so a moved tag
fails. The check is strict on purpose: every `source =` found anywhere, comments included, must be a whole line with
a quoted literal.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

REMOTE = "https://github.com/nubesegura/nubesegura-terraform-modules.git"
# Only a list of literal strings that ends the line is skipped: EventBridge patterns have `source = [...]`, while an
# expression such as `["./mod"][0]` is a valid module source.
ANY_SOURCE = re.compile(
    r"(?<![\w-])source(?:\s|/\*.*?\*/)*="
    r'(?!=|[ \t]*\[\s*(?:"[^"\n]*"\s*,?\s*)*\][ \t]*(?:(?:#|//)[^\n]*)?$)',
    re.DOTALL | re.MULTILINE,
)
SOURCE_LINE = re.compile(r'\s*source\s*=\s*"([^"]*)"\s*(?:(?:#|//).*)?')
BLOCK = re.compile(
    r"git::https://github\.com/nubesegura/nubesegura-terraform-modules\.git//blocks/(?:(?:aws|gcp)/)?[a-z0-9-]+"
    r"\?ref=(v\d+\.\d+\.\d+)"
)
LOCAL_UNIT = re.compile(
    r"\$\{(?:get_repo_root\(\)|local\.repo_root)\}/(?:aws/terraform//components|modules)/[a-z0-9-]+"
)
PROVIDER = re.compile(r"hashicorp/[a-z]+")
SHA = re.compile(r"[0-9a-f]{40}")
SKIPPED = {".terraform", ".terragrunt-cache", ".terraform.lock.hcl"}


def scan(tree: Path) -> tuple[set[str], list[str]]:
    """Return the block tags in use and the problems of the sources."""
    refs: set[str] = set()
    problems: list[str] = []
    for path in sorted(tree.rglob("*")):
        if not path.is_file() or SKIPPED.intersection(path.parts):
            continue
        if path.name.endswith((".tf.json", ".hcl.json")):
            problems.append(f"{path}: JSON configuration is not allowed")
            continue
        if path.suffix not in (".tf", ".hcl"):
            continue
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        for found in ANY_SOURCE.finditer(text):
            number = text.count("\n", 0, found.start()) + 1
            whole = SOURCE_LINE.fullmatch(lines[number - 1])
            value = whole.group(1) if whole else ""
            if block := BLOCK.fullmatch(value):
                refs.add(block.group(1))
            elif not (
                (path.suffix == ".tf" and PROVIDER.fullmatch(value))
                or (path.suffix == ".hcl" and LOCAL_UNIT.fullmatch(value))
            ):
                problems.append(f"{path}:{number}: source is not a shared block pinned with ?ref=vX.Y.Z")
    if not refs:
        problems.append(f"{tree}: no shared block source found")
    return refs, problems


def tag_commit(remote: str, ref: str) -> str:
    """Commit of a tag; an annotated tag lists it on the peeled line, which sorts last."""
    listed = subprocess.run(  # noqa: S603
        ["git", "ls-remote", remote, f"refs/tags/{ref}", f"refs/tags/{ref}^{{}}"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout.splitlines()
    rows = sorted((line.split("\t") for line in listed), key=lambda row: row[1])
    return rows[-1][0] if rows else ""


def main(root: Path, remote: str) -> int:
    tree = root / "aws" / "terraform"
    refs, problems = scan(tree)
    pins = [line.split() for line in (tree / "block-pins.txt").read_text(encoding="utf-8").splitlines()]
    for ref in sorted(refs):
        recorded = [row[1] for row in pins if len(row) == 2 and row[0] == ref]
        if len(recorded) != 1 or not SHA.fullmatch(recorded[0]):
            problems.append(f"block-pins.txt: no single commit SHA recorded for {ref}")
        elif tag_commit(remote, ref) != recorded[0]:
            problems.append(f"block-pins.txt: tag {ref} is missing or does not point to the recorded commit")
    for problem in problems:
        print(f"::error::{problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(Path.cwd(), os.environ.get("BLOCKS_REMOTE", REMOTE)))
