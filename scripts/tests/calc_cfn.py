"""Helpers of the calculator template tests: a CloudFormation YAML loader, the layout paths and the platform contract.

The contract names below are the ones of docs/platform-contract.md (version 1.1.0) of the platform repository that
this application reads. The owner map and the missing-parameter message live in scripts/contract_check.py (task M4.2);
the template tests import them from there.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[2]
AWS = REPO / "aws"
TEMPLATES = AWS / "templates"
PARAMETERS = AWS / "parameters"
ENVIRONMENTS = ("dev", "prod")
UNITS = ("security", "network", "registry", "database", "rotation", "identity", "storage", "proxytarget", "alarms")
MANDATORY_TAGS = ("team-owner", "project-name", "app-name", "repo-name", "env-type")
SSM_TYPE_PREFIX = "AWS::SSM::Parameter::Value<"
OWN_PREFIX = "/oecalc-eks/"
# Values of the application section of the contract (apps/<app>/..., written by the platform when the application is
# registered, published by the platform apps stack). Only the namespace is read here; the preflight requires it too.
APP_NAME = "calculator"
APP_CONTRACT_VALUES = (f"apps/{APP_NAME}/namespace",)


class _Loader(yaml.SafeLoader):
    """SafeLoader that turns the short CloudFormation tags into their long form."""


def _construct(loader: _Loader, tag_suffix: str, node: yaml.Node) -> Any:
    if isinstance(node, yaml.ScalarNode):
        value: Any = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        assert isinstance(node, yaml.MappingNode)
        value = loader.construct_mapping(node, deep=True)
    if tag_suffix == "Ref":
        return {"Ref": value}
    if tag_suffix == "GetAtt" and isinstance(value, str):
        return {"Fn::GetAtt": value.split(".", 1)}
    if tag_suffix == "Condition":
        return {"Condition": value}
    return {f"Fn::{tag_suffix}": value}


_Loader.add_multi_constructor("!", _construct)


def template_text(unit: str) -> str:
    return (TEMPLATES / f"{unit}.yaml").read_text(encoding="utf-8")


def load_template(unit: str) -> dict[str, Any]:
    data = yaml.load(template_text(unit), Loader=_Loader)  # noqa: S506 - SafeLoader subclass
    assert isinstance(data, dict)
    return data


def load_parameters(env: str) -> dict[str, dict[str, str]]:
    data: dict[str, dict[str, str]] = json.loads((PARAMETERS / f"{env}.json").read_text(encoding="utf-8"))
    return data


def load_stacks() -> dict[str, Any]:
    data: dict[str, Any] = json.loads((TEMPLATES / "stacks.json").read_text(encoding="utf-8"))
    return data


def walk(node: Any) -> Iterator[Any]:
    """Every node of a loaded template, depth first."""
    yield node
    if isinstance(node, dict):
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value)


def ssm_parameters(unit: str) -> dict[str, str]:
    """Parameters of the template whose type is an SSM parameter value: name -> type."""
    found: dict[str, str] = {}
    for name, spec in load_template(unit).get("Parameters", {}).items():
        if str(spec.get("Type", "")).startswith(SSM_TYPE_PREFIX):
            found[name] = spec["Type"]
    return found


def default_statements(statements: list[Any]) -> list[dict[str, Any]]:
    """The statements with the default store parameters: PostgreSQL present, no history table (spec 005)."""
    chosen: list[dict[str, Any]] = []
    for statement in statements:
        if "Fn::If" not in statement:
            chosen.append(statement)
        elif statement["Fn::If"][0] == "HasPostgres":
            chosen.append(statement["Fn::If"][1])
    return chosen
