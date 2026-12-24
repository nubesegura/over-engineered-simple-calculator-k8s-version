"""The scripts under test are not a package, and one of them uses a script of the AWS version."""

import sys
from pathlib import Path

GCP = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(GCP / "scripts"), str(GCP / "chart" / "tests"), str(GCP.parent / "chart" / "tests")]
