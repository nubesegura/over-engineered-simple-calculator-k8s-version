"""Static checks of the Google workflows. The ones of AWS have their own tests, which also read these files."""

from __future__ import annotations

import os
import re
import subprocess
from typing import Any

import pytest
import yaml
from script_case import REPO

WORKFLOWS = REPO / ".github/workflows"
UNITS = REPO / "gcp/terraform/environments"
CLOUD = ("gcp-deploy.yml", "gcp-destroy.yml")
KEPT = {"security", "history"}
Doc = dict[Any, Any]


def load(name: str) -> Doc:
    document: Doc = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return document


def texts(job: Doc) -> list[str]:
    """One text per step: name, action and script."""
    return [" ".join(str(step.get(key, "")) for key in ("name", "uses", "run")) for step in job.get("steps", [])]


def in_order(job: Doc, *parts: str) -> None:
    found = [next((i for i, text in enumerate(texts(job)) if part in text), -1) for part in parts]
    assert -1 not in found and found == sorted(found), dict(zip(parts, found, strict=True))


def step_of(job: Doc, name: str) -> Doc:
    step: Doc = next(step for step in job["steps"] if step["name"] == name)
    return step


def condition(job: Doc, part: str) -> str:
    return str(next(step for step, text in zip(job["steps"], texts(job), strict=True) if part in text).get("if"))


def refused(name: str, **env: str) -> bool:
    base = {"ENVIRONMENT": "dev", "REF": "refs/heads/develop", "MODE": "apply", "CONFIRM": "r", "REPO_NAME": "r",
            "PREVIEW_RUN": "11", "PLAN_DIGEST": "a" * 64, "PATH": os.environ["PATH"]}  # fmt: skip
    script = load(name)["jobs"]["request"]["steps"][0]["run"]
    done = subprocess.run(["bash", "-eo", "pipefail", "-c", script], env={**base, **env}, capture_output=True)
    return done.returncode != 0


@pytest.mark.parametrize("name", CLOUD)
def test_by_hand_only_and_refused_before_any_sign_in(name: str) -> None:
    document = load(name)
    assert list(document[True]) == ["workflow_dispatch"]  # YAML reads the key "on" as true
    assert document["permissions"] == {"contents": "read"}
    assert document["defaults"]["run"]["shell"] == "bash"
    jobs = document["jobs"]
    request = jobs["request"]
    assert "permissions" not in request and "environment" not in request and "secrets." not in str(request)
    assert "Refuse prod" in texts(request)[0]
    assert all(job is request or job["needs"] for job in jobs.values())
    assert not refused(name)
    assert refused(name, ENVIRONMENT="prod", REF="refs/heads/main")
    assert refused(name, REF="refs/heads/other")


@pytest.mark.parametrize(
    ("name", "signed_in"),
    [("gcp-deploy.yml", {"preview", "apply", "image", "smoke"}), ("gcp-destroy.yml", {"remove"})],
)
def test_only_the_jobs_with_a_session_get_an_identity_and_they_hide_values(name: str, signed_in: set[str]) -> None:
    jobs = load(name)["jobs"]
    assert {job for job in jobs if "gcp-session" in str(texts(jobs[job]))} == signed_in
    for job_name, job in jobs.items():
        if job_name in signed_in:
            assert job["permissions"] == {"contents": "read", "id-token": "write"}
            assert job["env"]["HIDE_VALUES"] == "true"
        else:
            assert "permissions" not in job, job_name
        assert not any("HIDE_VALUES" in str(step) for step in job.get("steps", []))


def test_a_change_needs_the_run_and_the_digest_of_its_preview() -> None:
    for name, first, change in (("gcp-deploy.yml", "preview", "apply"), ("gcp-destroy.yml", "list", "destroy")):
        assert load(name)[True]["workflow_dispatch"]["inputs"]["mode"]["default"] == first
        assert not refused(name, MODE=first, PREVIEW_RUN="", PLAN_DIGEST="", CONFIRM="")
        assert refused(name, MODE=change, PREVIEW_RUN="")
        assert refused(name, MODE=change, PLAN_DIGEST="a" * 63)
    for mode in ("disable", "destroy"):
        assert refused("gcp-destroy.yml", MODE=mode, CONFIRM="other")


def test_every_variable_of_the_units_reaches_them() -> None:
    names = {n for p in UNITS.rglob("*.hcl") for n in re.findall(r'get_env\("(\w+)"', p.read_text(encoding="utf-8"))}
    assert "COGNITO_USER_POOL_ID" in names
    for name, job in (("gcp-deploy.yml", "preview"), ("gcp-deploy.yml", "apply"), ("gcp-destroy.yml", "remove")):
        assert names <= load(name)["jobs"][job]["env"].keys(), (name, job)


def test_the_units_run_after_the_ones_they_need() -> None:
    order = load("gcp-deploy.yml")["env"]["UNITS"].split()
    assert set(order) == {path.parent.name for path in (UNITS / "dev").glob("*/terragrunt.hcl")}
    for position, unit in enumerate(order):
        text = "".join(
            p.read_text("utf-8") for p in (UNITS / f"common/{unit}.hcl", UNITS / f"dev/{unit}/terragrunt.hcl")
        )
        assert set(re.findall(r'"\.\./([a-z]+)"', text)) <= set(order[:position]), unit
    assert set(load("gcp-destroy.yml")["env"]["UNITS"].split()) == set(order) - KEPT


def test_stores_keys_and_buckets_are_protected() -> None:
    deploy, destroy = (set(load(name)["env"]["PROTECTED_TYPES"].split()) for name in CLOUD)
    data = {"google_firestore_database", "google_sql_database_instance", "google_kms_key_ring", "google_kms_crypto_key"}
    assert data | {"google_storage_bucket", "google_secret_manager_secret"} <= deploy
    assert data <= destroy


def test_deploy_guards_before_apply() -> None:
    jobs = load("gcp-deploy.yml")["jobs"]
    in_order(jobs["request"], "Refuse prod", "source_guard.sh", "preflight.py config", "cost-estimate-gcp.md")
    session = ("Require every value", "gcp-session", "preflight.py contract")
    in_order(jobs["preview"], *session, "tf_units.sh preview", "plans.sh save")
    in_order(jobs["apply"], *session, "plans.sh get", "tf_units.sh apply", "plans.sh delete")
    assert "tf_units.sh apply" not in str(texts(jobs["preview"]))
    assert jobs["preview"]["if"] == "inputs.mode == 'preview'" and jobs["apply"]["if"] == "inputs.mode == 'apply'"
    save, get = step_of(jobs["preview"], "Save the plans"), step_of(jobs["apply"], "Get the plans of the preview")
    assert save["run"] == 'bash gcp/scripts/plans.sh save "$RUNNER_TEMP/plans" deploy | tee -a "$GITHUB_STEP_SUMMARY"'
    assert get["run"] == 'bash gcp/scripts/plans.sh get "$RUNNER_TEMP/plans" deploy'
    assert condition(jobs["apply"], "plans.sh delete") == "always() && steps.plans.outcome == 'success'"


def test_a_release_is_checked_scanned_recorded_and_tested_in_that_order() -> None:
    jobs = load("gcp-deploy.yml")["jobs"]
    assert jobs["checks"]["uses"] == "./.github/workflows/gcp-ci.yml"
    assert jobs["core"]["uses"] == "./.github/workflows/ci.yml"
    assert "workflow_call" in load("ci.yml")[True]
    assert [jobs[name]["needs"] for name in ("checks", "core", "image", "record", "smoke")] == [
        "request", "request", ["checks", "core"], "image", "record"]  # fmt: skip
    assert {jobs[name]["if"] for name in ("checks", "core", "image")} == {"inputs.mode == 'release'"}
    assert not any("if" in jobs[name] for name in ("record", "smoke"))
    in_order(
        jobs["image"], "preflight.py contract", "preflight.py published", "docker buildx build", "preflight.py scan"
    )
    build = next(text for text in texts(jobs["image"]) if "docker buildx build" in text)
    for part in ("push-by-digest=true", "--provenance=false", "org.opencontainers.image.revision=$GITHUB_SHA"):
        assert part in build
    assert "--tag" not in build and " -t " not in build
    assert not any("continue-on-error" in step for job in jobs.values() for step in job.get("steps", []))
    digest = "${{ steps.publish.outputs.digest }}"
    assert jobs["image"]["outputs"] == {"digest": digest}
    assert step_of(jobs["image"], "Build and publish by digest")["id"] == "publish"
    scan = step_of(jobs["image"], "Stop on a serious finding with a fix")
    assert scan["env"]["IMAGE"] == "${{ steps.published.outputs.image_repository }}@" + digest
    assert "if" not in scan and scan["run"].strip() == (
        'python3 gcp/scripts/preflight.py scan --image "$IMAGE" --project "$GCP_PROJECT_ID" --accept "$ACCEPTED"'
        ' | tee -a "$GITHUB_STEP_SUMMARY"'
    )
    record = step_of(jobs["record"], "Record the release")["env"]
    assert record["IMAGE_DIGEST"] == "${{ needs.image.outputs.digest }}"
    assert record["CHART_REVISION"] == "${{ github.sha }}"
    assert load("gcp-deploy.yml")["env"]["APP"] == "calculator-gke"
    in_order(jobs["smoke"], "gcp-session", "preflight.py published", "smoke.py check")


def test_destroy_waits_for_the_entrance_and_keeps_the_history() -> None:
    jobs = load("gcp-destroy.yml")["jobs"]
    assert jobs["disable"]["if"] == "inputs.mode == 'disable'"
    assert "--mode disable" in str(texts(jobs["disable"]))
    remove = jobs["remove"]
    assert "needs.disable.result != 'failure'" in remove["if"]
    in_order(remove, "preview-destroy", "plans.sh save", "plans.sh get", "smoke.py gone", "tf_units.sh apply",
             "plans.sh delete", "leftovers.sh")  # fmt: skip
    assert 'save "$RUNNER_TEMP/plans" destroy |' in step_of(remove, "Save the plans of the removal")["run"]
    assert step_of(remove, "Get the plans of the list")["run"].endswith(' get "$RUNNER_TEMP/plans" destroy')
    for part in ("preview-destroy", "plans.sh save"):
        assert condition(remove, part) == "inputs.mode == 'list'"
    assert condition(remove, "smoke.py gone") == "inputs.mode != 'list'"
    for part in ("plans.sh get", "tf_units.sh apply"):
        assert condition(remove, part) == "inputs.mode == 'destroy'"


def test_ci_uses_no_secret_and_runs_every_job_of_the_script() -> None:
    document = load("gcp-ci.yml")
    assert document[True].keys() == {"pull_request", "push", "workflow_call"}
    paths = set(document[True]["pull_request"]["paths"])
    assert {"pyproject.toml", "scripts/requirements-dev.txt", "scripts/redaction.py"} <= paths
    assert paths == set(document[True]["push"]["paths"])
    assert not any("permissions" in job for job in document["jobs"].values())
    assert "secrets." not in str(document) and document["permissions"] == {"contents": "read"}
    called = re.findall(r"ci_local\.sh (\w+)", str(document))
    script = (REPO / "gcp/scripts/ci_local.sh").read_text(encoding="utf-8")
    assert sorted(called) == sorted(re.findall(r"^job_(\w+)\(\)", script, re.MULTILINE))
