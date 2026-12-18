#!/usr/bin/env python3
"""Change-set and replacement check of the moved templates (spec 003, task M6.2, requirement 10.2).

Compares this repository with the spec 002 originals and lists every resource that would be replaced, recreated,
deleted or moved to another stack, so that none changes silently. The comparison is offline: both sides are resolved
per environment (template defaults and parameter files, conditions, Ref, Sub, If and Join) and the replacement-forcing
(create-only) properties of every resource are compared.

Inputs committed in this repository (the CI of this repository cannot read the original one):

- scripts/replacement_baseline/baseline.json   snapshot of the originals (generated, see `generate`);
- scripts/replacement_baseline/accepted.json   reviewed differences; every finding must be listed there, with the
                                               status `intended` (stated by spec 003),
                                               `accepted-clean-environment` (owner decision that holds only while no
                                               spec 002 stack exists) or `pending` (owner decision open).

Source of the replacement-forcing properties: `createOnlyProperties` of the CloudFormation resource schemas shipped
with cfn-lint, plus SUPPLEMENTARY_CREATE_ONLY for the types whose schema omits them. A property whose update is
"Replacement" in the CloudFormation documentation but is not create-only in the schema, and a replacement caused by
something other than a property (for example a stack deleted by hand), cannot be seen here; the real change set of the
first deployment remains the final check.

Usage (from the repository root):

    python scripts/replacement_check.py check [--report FILE] [--strict] [--originals DIR]
    python scripts/replacement_check.py generate --originals DIR --commit HASH [--schemas DIR]

`check` exits 0 when every finding is listed (with `--strict`, also when none is `pending`), 1 otherwise.
`DIR` holds the originals (`templates/`, `parameters/`), for example a `git archive` of the original commit.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[1]
DATA = Path(__file__).resolve().parent / "replacement_baseline"
BASELINE = DATA / "baseline.json"
ACCEPTED = DATA / "accepted.json"
ENVIRONMENTS = ("dev", "prod")

# Types whose cfn-lint schema has no createOnlyProperties although the property update requires a replacement
# (CloudFormation User Guide, "Update requires: Replacement"). Reviewed by hand; extend when a new type is used.
SUPPLEMENTARY_CREATE_ONLY: dict[str, list[str]] = {
    "AWS::KMS::Key": ["/properties/KeySpec", "/properties/KeyUsage", "/properties/MultiRegion", "/properties/Origin"],
    "AWS::Serverless::Function": ["/properties/FunctionName"],
}

KINDS = ("replaced", "logical-id-changed", "relocated", "removed", "unit-moved-out", "stack-renamed")
STATUSES = ("intended", "accepted-clean-environment", "pending")
CLEAN_ENVIRONMENT = "accepted-clean-environment"
CLEAN_ENVIRONMENT_NOTE = (
    "Precondition: the environment is a first deployment into a clean account, with no spec 002 stack "
    "(stk-<region>-oecalc-eks-*). If such a stack exists, these are real replacements: AlreadyExists for the "
    "identity roles, and loss of data for the prod key, secrets, bucket and database instance."
)
PSEUDO_PREFIX = "AWS::"
SSM_TYPE_PREFIX = "AWS::SSM::Parameter::Value<"
PHYSICAL_NAME = re.compile(r"/\w*(?:Name|Identifier)$")
# Name properties that name another resource, unless the resource is of the type that owns the name.
REFERENCE_NAMES = {
    "/properties/RoleName": "AWS::IAM::Role",
    "/properties/ClusterName": "AWS::EKS::Cluster",
    "/properties/DBProxyName": "AWS::RDS::DBProxy",
}
SUB_VARIABLE = re.compile(r"\$\{([^}!]+)\}")
NO_VALUE = {"Ref": "AWS::NoValue"}


class _Loader(yaml.SafeLoader):
    """SafeLoader that turns the short CloudFormation tags into their long form."""


def _construct(loader: _Loader, tag_suffix: str, node: yaml.Node) -> Any:
    if isinstance(node, yaml.ScalarNode):
        value: Any = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)  # type: ignore[arg-type]
    if tag_suffix == "Ref":
        return {"Ref": value}
    if tag_suffix == "GetAtt" and isinstance(value, str):
        return {"Fn::GetAtt": value.split(".", 1)}
    if tag_suffix == "Condition":
        return {"Condition": value}
    return {f"Fn::{tag_suffix}": value}


_Loader.add_multi_constructor("!", _construct)


def load_template(path: Path) -> dict[str, Any]:
    loaded = yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)  # noqa: S506 (SafeLoader subclass)
    if not isinstance(loaded, dict):
        raise ValueError(f"{path} is not a template")
    return loaded


@dataclass
class Context:
    """Values used to resolve one template in one environment."""

    unit: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    ssm: set[str] = field(default_factory=set)
    resources: set[str] = field(default_factory=set)
    conditions: dict[str, bool] = field(default_factory=dict)


def build_context(template: dict[str, Any], env_values: dict[str, Any], unit: str, stack: str) -> Context:
    """Parameter values of one environment: the declared parameters, the file value or else the default."""
    context = Context(unit=unit, resources=set(template.get("Resources") or {}))
    context.params["AWS::StackName"] = stack
    for name, spec in (template.get("Parameters") or {}).items():
        if name in env_values:
            context.params[name] = env_values[name]
        elif "Default" in spec:
            context.params[name] = spec["Default"]
        else:
            continue
        if str(spec.get("Type", "")).startswith(SSM_TYPE_PREFIX):
            context.ssm.add(name)
    context.conditions = evaluate_conditions(template.get("Conditions") or {}, context)
    return context


def evaluate_conditions(declared: dict[str, Any], context: Context) -> dict[str, bool]:
    results: dict[str, bool] = {}

    def evaluate(expression: Any) -> bool:
        if not isinstance(expression, dict) or len(expression) != 1:
            raise ValueError(f"unsupported condition: {expression!r}")
        ((function, argument),) = expression.items()
        if function == "Condition":
            return results[argument] if argument in results else evaluate(declared[argument])
        if function == "Fn::Not":
            return not evaluate(argument[0])
        if function == "Fn::And":
            return all(evaluate(item) for item in argument)
        if function == "Fn::Or":
            return any(evaluate(item) for item in argument)
        if function == "Fn::Equals":
            left, right = (resolve(item, context) for item in argument)
            if not all(isinstance(side, str | int | float | bool) for side in (left, right)):
                raise ValueError(f"condition cannot be evaluated offline: {expression!r}")
            return str(left) == str(right)
        raise ValueError(f"unsupported condition function {function}")

    for name, expression in declared.items():
        results[name] = evaluate(expression)
    return results


def _substitute(text: str, variables: dict[str, Any], context: Context) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in variables and isinstance(variables[name], str | int | float | bool):
            return str(variables[name])
        if name in context.ssm:
            return "{ssm:" + str(context.params[name]) + "}"
        if name in context.params:
            return str(context.params[name])
        return match.group(0)

    return SUB_VARIABLE.sub(replace, text)


def resolve(value: Any, context: Context) -> Any:
    """Simplify an expression with the values of the environment; what cannot be known offline stays as it is."""
    if isinstance(value, list):
        return [resolve(item, context) for item in value]
    if not isinstance(value, dict):
        return value
    if len(value) == 1:
        ((function, argument),) = value.items()
        if function == "Ref" and argument in context.params:
            return {"ssm": context.params[argument]} if argument in context.ssm else context.params[argument]
        if function == "Ref" and argument in context.resources:
            return {"ref": f"{context.unit}/{argument}"}
        if function == "Fn::GetAtt" and argument[0] in context.resources:
            return {"ref": f"{context.unit}/{argument[0]}.{argument[1]}"}
        if function == "Fn::If" and argument[0] in context.conditions:
            return resolve(argument[1] if context.conditions[argument[0]] else argument[2], context)
        if function == "Fn::Sub":
            text, variables = (
                (argument, {}) if isinstance(argument, str) else (argument[0], resolve(argument[1], context))
            )
            return _substitute(text, variables, context)
        if function == "Fn::Join":
            parts = resolve(argument[1], context)
            if isinstance(parts, list) and all(isinstance(part, str) for part in parts):
                return str(argument[0]).join(parts)
            return {function: [argument[0], parts]}
    resolved = {key: resolve(item, context) for key, item in value.items()}
    return {key: item for key, item in resolved.items() if item != NO_VALUE}


def is_literal(value: Any) -> bool:
    """True when the value holds no reference that only the deployment can resolve."""
    if isinstance(value, str):
        return "${" not in value and "{ssm:" not in value
    if isinstance(value, list):
        return all(is_literal(item) for item in value)
    if isinstance(value, dict):
        return list(value) == ["ref"]
    return True


def _values_at(node: Any, segments: list[str]) -> Any:
    if not segments:
        return node
    if isinstance(node, list):
        return [_values_at(item, segments) for item in node]
    if isinstance(node, dict) and segments[0] in node:
        return _values_at(node[segments[0]], segments[1:])
    return None


def create_only_values(properties: dict[str, Any], paths: list[str]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for path in paths:
        segments = path.removeprefix("/properties/").split("/")
        values[path] = _values_at(properties, segments)
    return values


def snapshot_unit(
    template: dict[str, Any], env_values: dict[str, Any], create_only: dict[str, list[str]], unit: str, stack: str
) -> dict[str, Any]:
    """Active resources of a template in one environment (type, create-only values) and what other stacks can read.

    `exports` maps the export names of the outputs, and `published` the names of the SSM parameters created by the
    template, to the resolved value they carry.
    """
    context = build_context(template, env_values, unit, stack)
    resources: dict[str, Any] = {}
    published: dict[str, Any] = {}
    for logical_id, resource in (template.get("Resources") or {}).items():
        condition = resource.get("Condition")
        if condition is not None and not context.conditions[condition]:
            continue
        resource_type = resource["Type"]
        if resource_type not in create_only:
            raise ValueError(
                f"{logical_id}: type {resource_type} is not in the create-only table; regenerate the baseline"
            )
        properties = resolve(resource.get("Properties") or {}, context)
        resources[logical_id] = {
            "type": resource_type,
            "createOnly": create_only_values(properties, create_only[resource_type]),
        }
        if resource_type == "AWS::SSM::Parameter" and isinstance(properties.get("Name"), str):
            published[properties["Name"]] = properties.get("Value")
    exports: dict[str, Any] = {}
    for output in (template.get("Outputs") or {}).values():
        name = resolve((output.get("Export") or {}).get("Name"), context)
        if isinstance(name, str) and context.conditions.get(output.get("Condition", ""), True):
            exports[name] = resolve(output["Value"], context)
    return {"stack": stack, "resources": resources, "exports": exports, "published": published}


def link(value: Any, exports: dict[str, Any], published: dict[str, Any]) -> Any:
    """Replace an import or a read of an SSM parameter by the value that the publishing stack gives it."""
    if isinstance(value, list):
        return [link(item, exports, published) for item in value]
    if not isinstance(value, dict):
        return value
    if list(value) == ["Fn::ImportValue"] and value["Fn::ImportValue"] in exports:
        return exports[value["Fn::ImportValue"]]
    if list(value) == ["ssm"] and value["ssm"] in published:
        return published[value["ssm"]]
    return {key: link(item, exports, published) for key, item in value.items()}


def layout(root: Path) -> tuple[Path, Path]:
    """Folders of the templates and of the parameter files: `aws/` of this repository or the flat original layout."""
    if (root / "aws" / "templates" / "stacks.json").exists():
        return root / "aws" / "templates", root / "aws" / "parameters"
    return root / "templates", root / "parameters"


def snapshot_tree(root: Path, create_only: dict[str, list[str]]) -> dict[str, Any]:
    templates, parameters = layout(root)
    stacks = json.loads((templates / "stacks.json").read_text(encoding="utf-8"))
    result: dict[str, Any] = {}
    for env in ENVIRONMENTS:
        values = json.loads((parameters / f"{env}.json").read_text(encoding="utf-8"))["Parameters"]
        units = {
            entry["unit"]: snapshot_unit(
                load_template(templates / Path(entry["template"]).name),
                values,
                create_only,
                entry["unit"],
                entry["stack"],
            )
            for entry in stacks["environments"][env]
        }
        exports = {name: value for data in units.values() for name, value in data["exports"].items()}
        published = {name: value for data in units.values() for name, value in data["published"].items()}
        for data in units.values():
            for resource in data["resources"].values():
                resource["createOnly"] = link(resource["createOnly"], exports, published)
        result[env] = {unit: {"stack": data["stack"], "resources": data["resources"]} for unit, data in units.items()}
    return result


def types_in_tree(root: Path) -> set[str]:
    templates, _ = layout(root)
    found: set[str] = set()
    for path in templates.glob("*.yaml"):
        found.update(resource["Type"] for resource in (load_template(path).get("Resources") or {}).values())
    return found


def schema_directory() -> Path | None:
    spec = importlib.util.find_spec("cfnlint")
    if spec is None or not spec.submodule_search_locations:
        return None
    candidate = Path(next(iter(spec.submodule_search_locations))) / "data" / "schemas"
    return candidate if candidate.is_dir() else None


def create_only_table(types: set[str], schemas: Path) -> dict[str, list[str]]:
    """Create-only paths of each type from the cfn-lint resource schemas (region us-east-2, then the SAM provider)."""
    providers = [
        json.loads((schemas / "providers" / f"{name}.json").read_text(encoding="utf-8"))
        for name in ("us-east-2", "sam")
    ]
    table: dict[str, list[str]] = {}
    for resource_type in sorted(types):
        digest = next((provider[resource_type] for provider in providers if resource_type in provider), None)
        if digest is None:
            raise ValueError(f"no schema for {resource_type}")
        schema = json.loads((schemas / "resources" / f"{digest}.json").read_text(encoding="utf-8"))
        paths = list(schema.get("createOnlyProperties") or SUPPLEMENTARY_CREATE_ONLY.get(resource_type, []))
        table[resource_type] = sorted(paths)
    return table


@dataclass(frozen=True)
class Finding:
    kind: str
    env: str
    unit: str
    logical_id: str
    resource_type: str
    detail: str
    certain: bool = True

    def key(self) -> tuple[str, str, str, str]:
        return (self.kind, self.env, self.unit, self.logical_id)


def _changed_properties(old: dict[str, Any], new: dict[str, Any]) -> list[tuple[str, Any, Any]]:
    return [(path, old[path], new.get(path)) for path in old if old[path] != new.get(path)]


def _same_identity(old: dict[str, Any], new: dict[str, Any]) -> bool:
    return old["type"] == new["type"] and not _changed_properties(old["createOnly"], new["createOnly"])


def _name_values(resource: dict[str, Any]) -> list[Any]:
    """Literal physical names: the create-only properties that name the resource itself."""
    return [
        value
        for path, value in resource["createOnly"].items()
        if PHYSICAL_NAME.search(path)
        and REFERENCE_NAMES.get(path, resource["type"]) == resource["type"]
        and isinstance(value, str)
        and is_literal(value)
    ]


def compare(baseline: dict[str, Any], current: dict[str, Any]) -> list[Finding]:
    """Every difference between the originals and the current tree that replaces, deletes or relocates a resource."""
    findings: list[Finding] = []
    for env, old_units in baseline.items():
        new_units = current[env]
        for unit, old_unit in old_units.items():
            if unit not in new_units:
                types = ", ".join(sorted({r["type"] for r in old_unit["resources"].values()}))
                findings.append(Finding("unit-moved-out", env, unit, "*", "", f"stack {old_unit['stack']} ({types})"))
                moves = (
                    _removed_or_relocated(env, unit, lid, res, new_units) for lid, res in old_unit["resources"].items()
                )
                findings += [move for move in moves if move.kind == "relocated"]
                continue
            new_unit = new_units[unit]
            if new_unit["stack"] != old_unit["stack"]:
                findings.append(
                    Finding("stack-renamed", env, unit, "*", "", f"{old_unit['stack']} -> {new_unit['stack']}")
                )
            findings += _compare_unit(env, unit, old_unit["resources"], new_unit["resources"], new_units)
    return sorted(findings, key=lambda f: (f.env, f.unit, f.kind, f.logical_id))


def _compare_unit(
    env: str, unit: str, old: dict[str, Any], new: dict[str, Any], all_new: dict[str, Any]
) -> list[Finding]:
    findings: list[Finding] = []
    added = {lid: res for lid, res in new.items() if lid not in old}
    for logical_id, resource in old.items():
        if logical_id in new:
            findings += _compare_resource(env, unit, logical_id, resource, new[logical_id])
            continue
        twin = next((lid for lid, candidate in added.items() if _same_identity(resource, candidate)), None)
        if twin is not None:
            del added[twin]
            findings.append(
                Finding(
                    "logical-id-changed",
                    env,
                    unit,
                    logical_id,
                    resource["type"],
                    f"logical ID becomes {twin}: delete and create",
                )
            )
            continue
        findings.append(_removed_or_relocated(env, unit, logical_id, resource, all_new))
    return findings


def _compare_resource(env: str, unit: str, logical_id: str, old: dict[str, Any], new: dict[str, Any]) -> list[Finding]:
    if old["type"] != new["type"]:
        return [Finding("replaced", env, unit, logical_id, old["type"], f"type {old['type']} -> {new['type']}")]
    findings = []
    for path, before, after in _changed_properties(old["createOnly"], new["createOnly"]):
        certain = is_literal(before) and is_literal(after)
        how = "value differs" if certain else "references that cannot be compared offline"
        findings.append(
            Finding(
                "replaced",
                env,
                unit,
                logical_id,
                old["type"],
                f"{path.removeprefix('/properties/')}: {how}: {json.dumps(before)} -> {json.dumps(after)}",
                certain,
            )
        )
    return findings


def _removed_or_relocated(
    env: str, unit: str, logical_id: str, old: dict[str, Any], all_new: dict[str, Any]
) -> Finding:
    names = _name_values(old)
    if names:
        for other_unit, other in all_new.items():
            for other_id, candidate in other["resources"].items():
                if candidate["type"] == old["type"] and _name_values(candidate) == names:
                    detail = f"same physical name {names[0]} is created by {other_unit}/{other_id}"
                    return Finding("relocated", env, unit, logical_id, old["type"], detail)
    return Finding("removed", env, unit, logical_id, old["type"], "no longer in the template of this repository")


def load_accepted(path: Path = ACCEPTED) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = json.loads(path.read_text(encoding="utf-8"))["entries"]
    for entry in entries:
        if entry["kind"] not in KINDS or entry["status"] not in STATUSES or not entry["reason"]:
            raise ValueError(f"invalid accepted entry: {entry}")
    return entries


def _matches(entry: dict[str, str], finding: Finding) -> bool:
    return (
        entry["kind"] == finding.kind
        and entry["unit"] == finding.unit
        and entry["env"] in ("*", finding.env)
        and entry["logicalId"] in ("*", finding.logical_id)
    )


@dataclass
class Verdict:
    findings: list[Finding]
    unlisted: list[Finding]
    pending: list[Finding]
    clean: list[Finding]
    intended: list[Finding]
    stale: list[dict[str, str]]


def judge(findings: list[Finding], accepted: list[dict[str, str]]) -> Verdict:
    unlisted, pending, clean, intended = [], [], [], []
    used: set[int] = set()
    for finding in findings:
        hits = [index for index, entry in enumerate(accepted) if _matches(entry, finding)]
        used.update(hits)
        if not hits:
            unlisted.append(finding)
        elif any(accepted[index]["status"] == "pending" for index in hits):
            pending.append(finding)
        elif any(accepted[index]["status"] == CLEAN_ENVIRONMENT for index in hits):
            clean.append(finding)
        else:
            intended.append(finding)
    stale = [entry for index, entry in enumerate(accepted) if index not in used]
    return Verdict(findings, unlisted, pending, clean, intended, stale)


def _table(findings: list[Finding]) -> Iterator[str]:
    yield "| Env | Unit | Resource | Type | Cause |"
    yield "|---|---|---|---|---|"
    for f in findings:
        mark = "" if f.certain else " (unproven)"
        yield f"| {f.env} | {f.unit} | {f.logical_id} | {f.resource_type or '-'} | {f.detail}{mark} |"


def render_report(verdict: Verdict, baseline: dict[str, Any], current: dict[str, Any], source: dict[str, Any]) -> str:
    lines = ["# Replacement check (spec 003, M6.2)", ""]
    lines.append(
        f"Originals: {source['repository']} at commit {source['commit']}; "
        f"replacement-forcing properties: {source['schemas']}."
    )
    lines += ["", "## Changes per resource type", "", "| Type | Kind | Count |", "|---|---|---|"]
    counts = Counter((f.resource_type or "(stack)", f.kind) for f in verdict.findings)
    lines += [f"| {rtype} | {kind} | {count} |" for (rtype, kind), count in sorted(counts.items())]
    created = Counter(
        res["type"]
        for env, units in current.items()
        for unit, data in units.items()
        for lid, res in data["resources"].items()
        if unit not in baseline[env] or lid not in baseline[env][unit]["resources"]
    )
    lines += [
        "",
        "Created (new in this repository, not a replacement): "
        + ", ".join(f"{t} x{n}" for t, n in sorted(created.items())),
    ]
    by_status = (
        ("Needs owner decision (pending)", verdict.pending, ""),
        ("Unlisted (the check fails)", verdict.unlisted, ""),
        ("Accepted for a clean environment", verdict.clean, CLEAN_ENVIRONMENT_NOTE),
        ("Listed as intended by spec 003", verdict.intended, ""),
    )
    for title, items, note in by_status:
        lines += ["", f"## {title}: {len(items)}", ""]
        lines += [note, ""] if note else []
        lines += list(_table(items)) if items else ["None."]
    replacing = [f for f in verdict.findings if f.kind in ("replaced", "logical-id-changed", "relocated")]
    lines += ["", f"## Resources that would be replaced or recreated: {len(replacing)}", ""]
    lines += list(_table(replacing)) if replacing else ["None."]
    if verdict.stale:
        lines += ["", "## Accepted entries that match nothing (remove them)", ""]
        lines += [f"- {e['kind']} {e['env']} {e['unit']} {e['logicalId']}" for e in verdict.stale]
    return "\n".join(lines) + "\n"


def run_check(root: Path, originals: Path | None, report: Path | None, strict: bool) -> int:
    baseline_file = json.loads(BASELINE.read_text(encoding="utf-8"))
    table = baseline_file["createOnly"]
    baseline = snapshot_tree(originals, table) if originals else baseline_file["environments"]
    current = snapshot_tree(root, table)
    verdict = judge(compare(baseline, current), load_accepted())
    text = render_report(verdict, baseline, current, baseline_file["source"])
    if report:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 1 if verdict.unlisted or verdict.stale or (strict and verdict.pending) else 0


def run_generate(originals: Path, commit: str, schemas: Path | None, output: Path = BASELINE, root: Path = REPO) -> int:
    schema_root = schemas or schema_directory()
    if schema_root is None:
        print("cfn-lint schemas not found: pass --schemas", file=sys.stderr)
        return 2
    table = create_only_table(types_in_tree(originals) | types_in_tree(root), schema_root)
    version = (
        json.loads((schema_root / "version.json").read_text(encoding="utf-8"))
        if (schema_root / "version.json").exists()
        else {}
    )
    document = {
        "source": {
            "repository": "over-engineered-simple-calculator-aws-eks-version",
            "commit": commit,
            "schemas": f"createOnlyProperties of the cfn-lint resource schemas {json.dumps(version)}, us-east-2",
        },
        "createOnly": table,
        "environments": snapshot_tree(originals, table),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(document, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    print(f"baseline written: {output}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else "")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check")
    check.add_argument("--report", type=Path)
    check.add_argument("--strict", action="store_true")
    check.add_argument("--originals", type=Path)
    generate = sub.add_parser("generate")
    generate.add_argument("--originals", type=Path, required=True)
    generate.add_argument("--commit", required=True)
    generate.add_argument("--schemas", type=Path)
    args = parser.parse_args(argv)
    if args.command == "check":
        return run_check(REPO, args.originals, args.report, args.strict)
    return run_generate(args.originals, args.commit, args.schemas)


if __name__ == "__main__":
    sys.exit(main())
