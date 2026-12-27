"""Prod stateful resources are retained on delete or replacement; dev stays deletable.

DeletionPolicy and UpdateReplacePolicy take literal values only, so each resource is declared twice with opposite
conditions on EnvType (the pattern of DbInstanceDev / DbInstanceProd). The two copies must stay identical apart from
the Condition and the two policies, and nothing may reference a copy outside its own environment without an Fn::If.
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any

import pytest
from test_templates_m1 import load_cfn

PAIRS = [
    ("security.yaml", "DataKey", "DataKeyProd"),
    ("security.yaml", "PodsLogGroup", "PodsLogGroupProd"),
    ("storage.yaml", "IngestBucket", "IngestBucketProd"),
    ("database.yaml", "AppSecret", "AppSecretProd"),
    ("database.yaml", "CursorSecret", "CursorSecretProd"),
]
POLICY_KEYS = ("Condition", "DeletionPolicy", "UpdateReplacePolicy")


@pytest.mark.parametrize(("template", "dev", "prod"), PAIRS)
def test_prod_copy_is_retained_and_dev_copy_is_deletable(template: str, dev: str, prod: str) -> None:
    resources = load_cfn(template)["Resources"]
    for name, condition, policy in ((dev, "IsDev", "Delete"), (prod, "IsProd", "Retain")):
        # the dev application secret also goes with PostgreSQL (spec 005)
        assert resources[name]["Condition"] == ("PostgresDev" if name == "AppSecret" else condition)
        assert resources[name]["DeletionPolicy"] == policy
        assert resources[name]["UpdateReplacePolicy"] == policy


@pytest.mark.parametrize(("template", "dev", "prod"), PAIRS)
def test_the_two_copies_differ_only_in_condition_policies_and_the_environment_literals(
    template: str, dev: str, prod: str
) -> None:
    resources = load_cfn(template)["Resources"]
    a, b = copy.deepcopy(resources[dev]), copy.deepcopy(resources[prod])
    for key in POLICY_KEYS:
        a.pop(key), b.pop(key)
    if template == "storage.yaml":  # the lifecycle days are literals per copy (an Fn::If would be unreachable)
        for resource in (a, b):
            resource["Properties"].pop("LifecycleConfiguration")
    assert a == b


@pytest.mark.parametrize(("template", "dev", "prod"), PAIRS)
def test_references_to_either_copy_choose_by_condition(template: str, dev: str, prod: str) -> None:
    doc: dict[str, Any] = load_cfn(template)
    for name, section in [(k, v) for k, v in doc["Resources"].items() if k not in (dev, prod)] + [
        (k, v) for k, v in doc.get("Outputs", {}).items()
    ]:
        text = json.dumps(section)
        if re.search(rf"\b{dev}\b", text):
            assert re.search(rf"\b{prod}\b", text), f"{name} references {dev} without {prod}"
            assert "Fn::If" in text, name
