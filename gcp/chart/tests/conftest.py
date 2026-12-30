"""The AWS chart tests hold the deployment values and the helm call that these tests reuse."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "chart" / "tests"))
