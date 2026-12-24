from __future__ import annotations

import json
import subprocess
from typing import Any

from script_case import ScriptCase
from test_guards import plan

# Records each call, writes the plan file and answers "show" with the plan prepared for the unit.
TERRAGRUNT = """unit="$(basename "$PWD")"
shift 2
echo "$1 $unit $*" >>"$CALLS"
[ "${FAIL:-}" != "$1" ] || { printf "%s\\n" "value secret-looking" "Error: it failed" >&2; exit 1; }
case "$1" in
  plan) for a in "$@"; do case "$a" in -out=*) echo saved >"${a#-out=}" ;; esac; done ;;
  show) cat "$DATA/$unit.json" ;;
esac
"""
# The state bucket is a folder: one file per unit that has a state.
GCLOUD = """case "$2 $3" in
  "objects list") [ -z "${NO_LIST:-}" ] || exit 1
    echo base/dev/project/default.tfstate
    for f in "$DATA"/state/*; do [ ! -e "$f" ] || echo "repo/dev/$(basename "$f")/default.tfstate"; done ;;
  *) unit="${3%/default.tfstate}"; cat "$DATA/state/${unit##*/}" ;;
esac
"""


class TfUnitsTest(ScriptCase):
    def setUp(self) -> None:
        super().setUp()
        self.stub("terragrunt", TERRAGRUNT)
        self.stub("gcloud", GCLOUD)
        self.calls = self.root / "calls"
        (self.root / "data/state").mkdir(parents=True)
        for unit in ("one", "two"):
            self.write(f"gcp/terraform/environments/dev/{unit}/terragrunt.hcl", "")
            self.write(f"gcp/terraform/environments/common/{unit}.hcl", "")
            self.answer(unit, plan(("google_container_cluster", ["create"])))
        self.write("gcp/terraform/environments/common/two.hcl", 'dependency "one" {\n  config_path = "../one"\n}\n')

    def answer(self, unit: str, document: dict[str, Any]) -> None:
        self.write(f"data/{unit}.json", json.dumps(document))

    def state(self, unit: str, *resources: str) -> None:
        self.write(f"data/state/{unit}", json.dumps({"resources": resources}))

    def units(self, mode: str, *names: str, **env: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
        self.calls.unlink(missing_ok=True)
        result = self.run_script(
            "gcp/scripts/tf_units.sh", mode, "dev", str(self.root / "plans"), *names,
            CALLS=str(self.calls), DATA=str(self.root / "data"), PROTECTED_TYPES="google_container_cluster",
            STATE_BUCKET="b", REPO_NAME="repo", **env,
        )  # fmt: skip
        calls = self.calls.read_text(encoding="utf-8").splitlines() if self.calls.exists() else []
        return result, [" ".join(call.split()[:2]) for call in calls]

    def test_a_unit_waits_for_a_dependency_that_was_never_applied(self) -> None:
        for resources in (None, ()):  # no state, then an empty one
            with self.subTest(resources=resources):
                if resources is not None:
                    self.state("one", *resources)
                result, calls = self.units("preview", "one", "two")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(calls, ["plan one", "show one"])
                self.assertIn("waits for one", result.stdout)
        _, calls = self.units("apply", "one", "two")
        self.assertEqual(calls, ["show one", "apply one"])

    def test_preview_never_applies_and_apply_uses_the_saved_plans(self) -> None:
        self.state("one", "x")
        result, calls = self.units("preview", "one", "two")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["plan one", "show one", "plan two", "show two"])
        self.assertIn("create google_container_cluster.this", result.stdout)
        _, calls = self.units("apply", "one", "two")
        self.assertEqual(calls, ["show one", "show two", "apply one", "apply two"])
        self.assertIn("/plans/two.tfplan", self.calls.read_text(encoding="utf-8").splitlines()[-1])

    def test_a_unit_in_a_subfolder_has_its_own_plan(self) -> None:
        self.write("gcp/terraform/environments/dev/apps/one/terragrunt.hcl", "")
        self.write("gcp/terraform/environments/common/apps.hcl", "")
        self.assertEqual(self.units("preview", "apps/one")[1], ["plan one", "show one"])
        self.assertTrue((self.root / "plans/apps-one.tfplan").exists())
        self.assertEqual(self.units("apply", "apps/one")[1], ["show one", "apply one"])

    def test_a_removal_skips_what_is_already_gone(self) -> None:
        self.state("one", "x")
        self.state("two")
        result, calls = self.units("preview-destroy", "two", "one")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["plan one", "show one"])
        self.assertIn(" -destroy ", self.calls.read_text(encoding="utf-8"))
        self.assertIn("### two\nalready removed", result.stdout)

    def test_a_protected_change_stops_before_any_apply(self) -> None:
        self.state("one", "x")
        self.units("preview", "one", "two")
        self.answer("two", plan(("google_container_cluster", ["delete", "create"])))
        result, calls = self.units("apply", "one", "two")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, ["show one", "show two"])

    def test_missing_unit_no_units_or_unreadable_states_stop(self) -> None:
        self.assertNotEqual(self.units("preview", "three")[0].returncode, 0)
        self.assertNotEqual(self.units("preview")[0].returncode, 0)
        self.assertNotEqual(self.units("preview", "one", NO_LIST="1")[0].returncode, 0)

    def test_a_state_that_is_not_understood_stops(self) -> None:
        for text in ("", "not json", "{}", '{"resources": "x"}'):
            self.write("data/state/one", text)
            for mode, unit in (("preview-destroy", "one"), ("preview", "two")):
                with self.subTest(text=text, mode=mode):
                    result, calls = self.units(mode, unit)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("the state of one could not be read", result.stderr)
                    self.assertEqual(calls, [])

    def test_values_of_a_failed_run_can_be_hidden(self) -> None:
        for step in ("plan", "show"):
            with self.subTest(step=step):
                result, _ = self.units("preview", "one", FAIL=step, HIDE_VALUES="true")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Error: it failed", result.stderr)
                self.assertNotIn("secret-looking", result.stderr)
