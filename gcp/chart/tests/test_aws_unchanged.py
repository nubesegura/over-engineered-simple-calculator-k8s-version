"""The text that the shared chart renders for AWS, compared byte by byte with the saved one.

After a wanted change of the AWS chart, run the tests once with UPDATE_AWS_RENDER=1 and review the difference.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from chart_support import HELM_MISSING, find_helm, helm_args, run_helm

pytestmark = pytest.mark.skipif(find_helm() is None, reason=HELM_MISSING)

GOLDEN = Path(__file__).parent / "golden"
DYNAMODB = {"app.dataStore": "dynamodb", "app.historyTableName": "tb-useast2-oecalc-example"}


@pytest.mark.parametrize(
    ("name", "env", "overrides"),
    [("aws-dev", "dev", {}), ("aws-prod", "prod", {}), ("aws-dev-dynamodb", "dev", DYNAMODB)],
)
def test_the_aws_render_is_the_saved_one(name: str, env: str, overrides: dict[str, str]) -> None:
    result = run_helm("template", helm_args(env, overrides))
    assert result.returncode == 0, result.stderr
    saved = GOLDEN / f"{name}.yaml"
    if os.environ.get("UPDATE_AWS_RENDER") == "1":
        saved.write_bytes(result.stdout.encode("utf-8"))
    assert result.stdout.encode("utf-8") == saved.read_bytes()


def test_prod_still_refuses_dynamodb() -> None:
    result = run_helm("template", helm_args("prod", DYNAMODB))
    assert result.returncode != 0
    assert "app.dataStore=dynamodb is for dev only" in result.stderr
