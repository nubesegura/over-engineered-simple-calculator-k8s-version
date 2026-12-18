"""Tests of the replacement check (spec 003, M6.2): resolution, comparison, the verdict and the committed baseline."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import replacement_check as rc

TABLE = {
    "AWS::IAM::Role": ["/properties/RoleName"],
    "AWS::SSM::Parameter": ["/properties/Name"],
    "AWS::S3::Bucket": ["/properties/BucketName"],
}


def template(**resources: Any) -> dict[str, Any]:
    return {
        "Parameters": {
            "EnvType": {"Type": "String", "Default": "dev"},
            "Key": {"Type": "AWS::SSM::Parameter::Value<String>"},
        },
        "Conditions": {"IsProd": {"Fn::Equals": [{"Ref": "EnvType"}, "prod"]}},
        "Resources": resources,
    }


def role(name: Any) -> dict[str, Any]:
    return {"Type": "AWS::IAM::Role", "Properties": {"RoleName": name}}


def unit(**resources: Any) -> dict[str, Any]:
    return {"stack": "stack-a", "resources": resources}


def res(resource_type: str = "AWS::IAM::Role", **values: Any) -> dict[str, Any]:
    return {"type": resource_type, "createOnly": {f"/properties/{k}": v for k, v in values.items()}}


# --- resolution -------------------------------------------------------------------------------------------------


def test_resolve_parameters_sub_if_join_and_references() -> None:
    tmpl = template(Bucket={"Type": "AWS::S3::Bucket"})
    context = rc.build_context(tmpl, {"EnvType": "prod", "Key": "/p/k"}, "u", "stack-a")
    assert rc.resolve({"Fn::Sub": "r-${EnvType}-${AWS::Region}"}, context) == "r-prod-${AWS::Region}"
    assert rc.resolve({"Fn::Sub": ["${a}-${EnvType}", {"a": "x"}]}, context) == "x-prod"
    assert rc.resolve({"Fn::If": ["IsProd", "p", "d"]}, context) == "p"
    assert rc.resolve({"Fn::Join": ["-", ["a", {"Ref": "EnvType"}]]}, context) == "a-prod"
    assert rc.resolve({"Fn::Join": ["-", ["a", {"Ref": "Other"}]]}, context)["Fn::Join"][1][1] == {"Ref": "Other"}
    assert rc.resolve({"Ref": "Key"}, context) == {"ssm": "/p/k"}
    assert rc.resolve({"Fn::Sub": "${Key}"}, context) == "{ssm:/p/k}"
    assert rc.resolve({"Ref": "Bucket"}, context) == {"ref": "u/Bucket"}
    assert rc.resolve({"Fn::GetAtt": ["Bucket", "Arn"]}, context) == {"ref": "u/Bucket.Arn"}
    assert rc.resolve({"a": {"Ref": "AWS::NoValue"}, "b": 1}, context) == {"b": 1}


def test_default_is_used_when_the_file_has_no_value() -> None:
    context = rc.build_context(template(), {"Unknown": "x"}, "u", "s")
    assert context.params["EnvType"] == "dev" and "Unknown" not in context.params
    assert context.conditions == {"IsProd": False}


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ({"Fn::Not": [{"Condition": "IsDev"}]}, False),
        ({"Fn::And": [{"Condition": "IsDev"}, {"Fn::Equals": ["a", "a"]}]}, True),
        ({"Fn::Or": [{"Fn::Equals": ["a", "b"]}, {"Condition": "IsDev"}]}, True),
    ],
)
def test_conditions(expression: dict[str, Any], expected: bool) -> None:
    context = rc.Context(params={"EnvType": "dev"})
    declared = {"IsDev": {"Fn::Equals": [{"Ref": "EnvType"}, "dev"]}, "X": expression}
    assert rc.evaluate_conditions(declared, context)["X"] is expected


def test_condition_that_cannot_be_evaluated_is_an_error() -> None:
    with pytest.raises(ValueError, match="offline"):
        rc.evaluate_conditions({"X": {"Fn::Equals": [{"Ref": "Missing"}, "a"]}}, rc.Context())
    with pytest.raises(ValueError, match="unsupported"):
        rc.evaluate_conditions({"X": {"Fn::Weird": []}}, rc.Context())


def test_snapshot_unit_skips_inactive_resources_and_links_exports() -> None:
    tmpl = template(
        A={**role({"Fn::Sub": "r-${EnvType}"}), "Condition": "IsProd"},
        B=role({"Fn::Sub": "b-${EnvType}"}),
        P={"Type": "AWS::SSM::Parameter", "Properties": {"Name": "/n", "Value": {"Fn::GetAtt": ["B", "Arn"]}}},
    )
    tmpl["Outputs"] = {"O": {"Value": {"Ref": "B"}, "Export": {"Name": {"Fn::Sub": "${AWS::StackName}:B"}}}}
    snap = rc.snapshot_unit(tmpl, {}, TABLE, "u", "s")
    assert sorted(snap["resources"]) == ["B", "P"]
    assert snap["resources"]["B"]["createOnly"] == {"/properties/RoleName": "b-dev"}
    assert snap["exports"] == {"s:B": {"ref": "u/B"}}
    assert snap["published"] == {"/n": {"ref": "u/B.Arn"}}
    linked = rc.link([{"Fn::ImportValue": "s:B"}, {"ssm": "/n"}, {"ssm": "/other"}], snap["exports"], snap["published"])
    assert linked == [{"ref": "u/B"}, {"ref": "u/B.Arn"}, {"ssm": "/other"}]


def test_a_type_missing_from_the_table_is_refused() -> None:
    with pytest.raises(ValueError, match="create-only table"):
        rc.snapshot_unit(template(X={"Type": "AWS::Foo::Bar"}), {}, TABLE, "u", "s")


def test_create_only_values_follow_lists_and_missing_properties() -> None:
    props = {"A": [{"B": 1}, {"B": 2}], "C": {"D": "x"}}
    values = rc.create_only_values(props, ["/properties/A/B", "/properties/C/D", "/properties/E"])
    assert values == {"/properties/A/B": [1, 2], "/properties/C/D": "x", "/properties/E": None}


# --- comparison -------------------------------------------------------------------------------------------------


def kinds(old: dict[str, Any], new: dict[str, Any]) -> list[tuple[str, str]]:
    findings = rc.compare({"dev": old}, {"dev": new})
    return [(f.kind, f.logical_id) for f in findings]


def test_identical_trees_have_no_findings() -> None:
    tree = {"u": unit(R=res(RoleName="r"))}
    assert kinds(tree, copy.deepcopy(tree)) == []


def test_changed_physical_name_is_a_certain_replacement() -> None:
    findings = rc.compare({"dev": {"u": unit(R=res(RoleName="a"))}}, {"dev": {"u": unit(R=res(RoleName="b"))}})
    assert [(f.kind, f.certain) for f in findings] == [("replaced", True)]
    assert "RoleName" in findings[0].detail


def test_reference_that_cannot_be_compared_is_unproven() -> None:
    old = {"u": unit(R=res(RoleName={"ref": "u/X"}))}
    new = {"u": unit(R=res(RoleName={"ssm": "/platform/x"}))}
    findings = rc.compare({"dev": old}, {"dev": new})
    assert [(f.kind, f.certain) for f in findings] == [("replaced", False)]


def test_same_reference_is_not_a_change() -> None:
    tree = {"u": unit(R=res(RoleName={"ref": "u/X"}))}
    assert kinds(tree, copy.deepcopy(tree)) == []


def test_type_change_is_a_replacement() -> None:
    old = {"u": unit(R=res("AWS::IAM::Role", RoleName="a"))}
    new = {"u": unit(R=res("AWS::S3::Bucket", BucketName="a"))}
    assert kinds(old, new) == [("replaced", "R")]


def test_removed_logical_id_and_new_resources() -> None:
    old = {"u": unit(R=res(RoleName="a"))}
    new = {"u": unit(Other=res("AWS::S3::Bucket", BucketName="b"))}
    assert kinds(old, new) == [("removed", "R")]


def test_logical_id_change_with_the_same_identity_is_reported() -> None:
    old = {"u": unit(Key=res("AWS::S3::Bucket", BucketName=None))}
    new = {"u": unit(KeyProd=res("AWS::S3::Bucket", BucketName=None))}
    assert kinds(old, new) == [("logical-id-changed", "Key")]


def test_same_physical_name_in_another_unit_is_a_relocation_even_from_a_moved_out_unit() -> None:
    old = {"u": unit(R=res(RoleName="a")), "gone": unit(G=res(RoleName="g"))}
    new = {"v": unit(N=res(RoleName="a")), "w": unit(M=res(RoleName="g"))}
    result = rc.compare({"dev": old}, {"dev": new})
    assert sorted((f.kind, f.unit, f.logical_id) for f in result) == [
        ("relocated", "gone", "G"),
        ("relocated", "u", "R"),
        ("unit-moved-out", "gone", "*"),
        ("unit-moved-out", "u", "*"),
    ]


def test_a_name_that_refers_to_another_resource_is_not_a_physical_name() -> None:
    policy = {
        "type": "AWS::IAM::RolePolicy",
        "createOnly": {"/properties/RoleName": "r", "/properties/PolicyName": None},
    }
    assert rc._name_values(policy) == []


def test_renamed_stack_is_reported() -> None:
    old = {"u": {"stack": "a", "resources": {}}}
    new = {"u": {"stack": "b", "resources": {}}}
    assert [f.kind for f in rc.compare({"dev": old}, {"dev": new})] == ["stack-renamed"]


# --- verdict ----------------------------------------------------------------------------------------------------


def entry(
    kind: str, logical_id: str = "R", status: str = "intended", unit_name: str = "u", env: str = "*"
) -> dict[str, str]:
    return {"kind": kind, "env": env, "unit": unit_name, "logicalId": logical_id, "status": status, "reason": "because"}


def test_an_unlisted_replacement_fails_and_a_listed_one_does_not() -> None:
    findings = rc.compare({"dev": {"u": unit(R=res(RoleName="a"))}}, {"dev": {"u": unit(R=res(RoleName="b"))}})
    assert rc.judge(findings, []).unlisted == findings
    listed = rc.judge(findings, [entry("replaced")])
    assert listed.unlisted == [] and listed.intended == findings and listed.stale == []


def test_pending_entries_and_stale_entries_are_separated() -> None:
    findings = [rc.Finding("removed", "dev", "u", "R", "AWS::IAM::Role", "gone")]
    verdict = rc.judge(findings, [entry("removed", status="pending"), entry("removed", "Other")])
    assert verdict.pending == findings and [e["logicalId"] for e in verdict.stale] == ["Other"]


def test_entry_for_another_environment_does_not_match() -> None:
    findings = [rc.Finding("removed", "dev", "u", "R", "AWS::IAM::Role", "gone")]
    assert rc.judge(findings, [entry("removed", env="prod")]).unlisted == findings


def test_invalid_accepted_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "accepted.json"
    path.write_text(json.dumps({"entries": [{**entry("removed"), "status": "maybe"}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid"):
        rc.load_accepted(path)


# --- the committed baseline against this tree --------------------------------------------------------------------


@pytest.fixture(scope="module")
def baseline_file() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(rc.BASELINE.read_text(encoding="utf-8"))
    return loaded


@pytest.fixture(scope="module")
def current(baseline_file: dict[str, Any]) -> dict[str, Any]:
    return rc.snapshot_tree(rc.REPO, baseline_file["createOnly"])


def test_every_difference_with_the_originals_is_listed(baseline_file: dict[str, Any], current: dict[str, Any]) -> None:
    verdict = rc.judge(rc.compare(baseline_file["environments"], current), rc.load_accepted())
    assert [f.key() for f in verdict.unlisted] == []
    assert verdict.stale == []


def test_the_baseline_names_its_origin(baseline_file: dict[str, Any]) -> None:
    source = baseline_file["source"]
    assert source["commit"] and "createOnlyProperties" in source["schemas"]


def test_dev_keeps_the_logical_ids_of_the_originals(baseline_file: dict[str, Any], current: dict[str, Any]) -> None:
    findings = rc.compare(baseline_file["environments"], current)
    assert [f.logical_id for f in findings if f.env == "dev" and f.kind == "logical-id-changed"] == []


def test_planted_changes_are_not_silent(baseline_file: dict[str, Any], current: dict[str, Any]) -> None:
    accepted = rc.load_accepted()
    planted = copy.deepcopy(current)
    planted["dev"]["registry"]["resources"]["Repository"]["createOnly"]["/properties/RepositoryName"] = "other"
    planted["dev"]["storage"]["stack"] = "renamed"
    del planted["prod"]["database"]["resources"]["Proxy"]
    verdict = rc.judge(rc.compare(baseline_file["environments"], planted), accepted)
    assert sorted(f.key() for f in verdict.unlisted) == [
        ("removed", "prod", "database", "Proxy"),
        ("replaced", "dev", "registry", "Repository"),
        ("stack-renamed", "dev", "storage", "*"),
    ]


def test_retained_stack_names_match_the_original_ones(baseline_file: dict[str, Any], current: dict[str, Any]) -> None:
    for env, units in current.items():
        for name, data in units.items():
            if name in baseline_file["environments"][env]:
                assert data["stack"] == baseline_file["environments"][env][name]["stack"]


def test_check_writes_the_report(tmp_path: Path) -> None:
    report = tmp_path / "out" / "report.md"
    assert rc.main(["check", "--report", str(report)]) == 0
    text = report.read_text(encoding="utf-8")
    for heading in (
        "## Changes per resource type",
        "## Needs owner decision (pending)",
        "## Resources that would be replaced",
    ):
        assert heading in text


def test_strict_passes_when_no_decision_is_pending() -> None:
    assert rc.main(["check", "--strict"]) == 0


# --- generating a baseline ---------------------------------------------------------------------------------------


def write_tree(root: Path, flat: bool, role_name: str) -> None:
    templates = root / ("templates" if flat else "aws/templates")
    parameters = root / ("parameters" if flat else "aws/parameters")
    templates.mkdir(parents=True)
    parameters.mkdir(parents=True)
    body = (
        'Resources:\n  R:\n    Type: AWS::IAM::Role\n    Properties:\n      RoleName: !Sub "'
        + role_name
        + '-${EnvType}"\n'
    )
    (templates / "a.yaml").write_text("Parameters:\n  EnvType:\n    Type: String\n" + body, encoding="utf-8")
    stacks = {
        "repository": "orig",
        "environments": {env: [{"unit": "a", "stack": f"s-{env}", "template": "a.yaml"}] for env in rc.ENVIRONMENTS},
    }
    (templates / "stacks.json").write_text(json.dumps(stacks), encoding="utf-8")
    for env in rc.ENVIRONMENTS:
        (parameters / f"{env}.json").write_text(json.dumps({"Parameters": {"EnvType": env}}), encoding="utf-8")


def write_schemas(root: Path) -> None:
    (root / "providers").mkdir(parents=True)
    (root / "resources").mkdir()
    for name in ("us-east-2", "sam"):
        (root / "providers" / f"{name}.json").write_text(
            json.dumps({"AWS::IAM::Role": "h"} if name != "sam" else {}), encoding="utf-8"
        )
    (root / "resources" / "h.json").write_text(
        json.dumps({"createOnlyProperties": ["/properties/RoleName"]}), encoding="utf-8"
    )
    (root / "version.json").write_text(json.dumps({"schema_date": "2026-01-01"}), encoding="utf-8")


def test_generate_builds_a_baseline_that_detects_a_rename(tmp_path: Path) -> None:
    write_tree(tmp_path / "orig", flat=True, role_name="old")
    write_tree(tmp_path / "now", flat=False, role_name="new")
    write_schemas(tmp_path / "schemas")
    output = tmp_path / "baseline.json"
    assert rc.run_generate(tmp_path / "orig", "abc1234", tmp_path / "schemas", output, tmp_path / "now") == 0
    document = json.loads(output.read_text(encoding="utf-8"))
    assert document["source"]["commit"] == "abc1234"
    assert document["createOnly"] == {"AWS::IAM::Role": ["/properties/RoleName"]}
    now = rc.snapshot_tree(tmp_path / "now", document["createOnly"])
    findings = rc.compare(document["environments"], now)
    assert sorted((f.env, f.kind, f.logical_id) for f in findings) == [
        ("dev", "replaced", "R"),
        ("prod", "replaced", "R"),
    ]
    assert "old-dev" in findings[0].detail and "new-dev" in findings[0].detail


def test_generate_without_schemas_reports_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rc, "schema_directory", lambda: None)
    assert rc.run_generate(tmp_path, "x", None, tmp_path / "b.json") == 2


def test_a_type_without_a_schema_is_refused(tmp_path: Path) -> None:
    write_schemas(tmp_path)
    with pytest.raises(ValueError, match="no schema"):
        rc.create_only_table({"AWS::Foo::Bar"}, tmp_path)


def test_supplementary_table_covers_the_types_whose_schema_has_no_create_only(tmp_path: Path) -> None:
    write_schemas(tmp_path)
    (tmp_path / "providers" / "us-east-2.json").write_text(json.dumps({"AWS::KMS::Key": "k"}), encoding="utf-8")
    (tmp_path / "resources" / "k.json").write_text("{}", encoding="utf-8")
    table = rc.create_only_table({"AWS::KMS::Key"}, tmp_path)
    assert "/properties/KeySpec" in table["AWS::KMS::Key"]


def test_clean_environment_status_is_its_own_group_and_does_not_block_strict() -> None:
    findings = [rc.Finding("removed", "dev", "u", "R", "AWS::IAM::Role", "gone")]
    verdict = rc.judge(findings, [entry("removed", status="accepted-clean-environment")])
    assert verdict.clean == findings and verdict.pending == [] and verdict.intended == [] and verdict.unlisted == []


def test_report_states_the_precondition_of_the_clean_environment_section() -> None:
    findings = [rc.Finding("removed", "dev", "u", "R", "AWS::IAM::Role", "gone")]
    verdict = rc.judge(findings, [entry("removed", status="accepted-clean-environment")])
    text = rc.render_report(verdict, {"dev": {}}, {"dev": {}}, {"repository": "r", "commit": "c", "schemas": "s"})
    section = text.split("## Accepted for a clean environment: 1")[1].split("## ")[0]
    assert "no spec 002 stack" in section and "| R |" in section


def test_the_committed_decisions_leave_nothing_pending() -> None:
    entries = rc.load_accepted()
    assert [e for e in entries if e["status"] == "pending"] == []
    assert all("spec 002 stack exists" in e["reason"] for e in entries if e["status"] == "accepted-clean-environment")


def test_strict_fails_when_an_entry_is_pending_and_plain_check_does_not(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = rc.load_accepted()
    entries[0] = {**entries[0], "status": "pending"}
    monkeypatch.setattr(rc, "load_accepted", lambda: entries)
    assert rc.main(["check"]) == 0
    assert rc.main(["check", "--strict"]) == 1
