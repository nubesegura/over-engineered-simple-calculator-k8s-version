"""The calculator is deployed by Argo CD only: no script or workflow of this repository installs a release."""

from __future__ import annotations

import re
from pathlib import Path

from conftest import REPO

WRITE_COMMANDS = re.compile(
    r"\b(helm\s+(upgrade|install|uninstall)|kubectl\s+(--\S+\s+\S+\s+)*(apply|delete|create|patch))\b"
)


def scanned() -> list[Path]:
    found = [*(REPO / "scripts").glob("*.sh"), *(REPO / "scripts").glob("*.py")]
    found += list((REPO / ".github" / "workflows").glob("*.yml"))
    return sorted(found)


def test_nothing_writes_to_the_cluster_or_installs_a_release() -> None:
    offenders: list[str] = []
    for path in scanned():
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if line.lstrip().startswith("#"):
                continue
            if WRITE_COMMANDS.search(line):
                offenders.append(f"{path.relative_to(REPO).as_posix()}:{number}")
    assert offenders == []


def test_the_old_release_path_files_are_gone() -> None:
    for name in ("helm_deploy.sh", "helm_uninstall.sh", "helm_addons.sh", "argocd_register.sh", "buildspec.yml"):
        assert not (REPO / "scripts" / name).exists(), name


def test_the_scanner_would_catch_a_release_command() -> None:
    for line in (
        "helm upgrade --install calculator chart/",
        "  helm install x y",
        "helm uninstall calculator",
        "kubectl apply -f x.yaml",
    ):
        assert WRITE_COMMANDS.search(line)
    assert not WRITE_COMMANDS.search("helm list --short")
