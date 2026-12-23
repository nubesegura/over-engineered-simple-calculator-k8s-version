"""Block pin check: a branch source and a wrong commit must fail."""

from __future__ import annotations

import subprocess
from pathlib import Path

import block_pins
import pytest

SOURCE = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/sqs-queue?ref="


def git(cwd: Path, *args: str) -> str:
    identity = ["-c", "user.name=ci", "-c", "user.email=ci@example.com", "-c", "commit.gpgsign=false"]
    command = ["git", *identity, *args]
    return subprocess.run(command, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()  # noqa: S603


@pytest.mark.parametrize(("ref", "recorded", "expected"), [("v0.1.0", "", 0), ("main", "", 1), ("v0.1.0", "0" * 40, 1)])
def test_sources_and_commits(tmp_path: Path, ref: str, recorded: str, expected: int) -> None:
    remote = tmp_path / "remote"
    remote.mkdir()
    git(remote, "init", "-q")
    git(remote, "commit", "-q", "--allow-empty", "-m", "release")
    git(remote, "tag", "v0.1.0")
    tree = tmp_path / "aws" / "terraform"
    tree.mkdir(parents=True)
    (tree / "main.tf").write_text(f'module "queue" {{\n  source = "{SOURCE}{ref}"\n}}\n', encoding="utf-8")
    commit = recorded or git(remote, "rev-parse", "HEAD")
    (tree / "block-pins.txt").write_text(f"v0.1.0 {commit}\n", encoding="utf-8")

    assert block_pins.main(tmp_path, str(remote)) == expected
