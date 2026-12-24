"""Shared by the script tests: a temporary copy of the scripts and simulated command-line tools."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


class ScriptCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "repo"
        self.bin = self.root.parent / "bin"
        self.bin.mkdir()
        shutil.copytree(
            REPO / "gcp/scripts", self.root / "gcp/scripts", ignore=shutil.ignore_patterns("tests", "__pycache__")
        )

    def write(self, path: str, text: str) -> Path:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return target

    def stub(self, name: str, body: str) -> None:
        tool = self.bin / name
        tool.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
        tool.chmod(0o755)

    def run_script(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        environ = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}", **env}
        return subprocess.run(["bash", *args], cwd=self.root, env=environ, capture_output=True, text=True, check=False)
