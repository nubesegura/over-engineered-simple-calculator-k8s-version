from __future__ import annotations

import re
import subprocess

from script_case import ScriptCase

BASE = {
    "STATE_BUCKET": "state",
    "REPO_NAME": "repo",
    "ENVIRONMENT": "dev",
    "GITHUB_SHA": "a" * 40,
    "GITHUB_RUN_ID": "11",
}


class PlansTest(ScriptCase):
    def setUp(self) -> None:
        super().setUp()
        (self.root / "store").mkdir()
        # gs://state/<path> is a file of the folder store
        self.stub(
            "gcloud",
            'local_path() { case "$1" in gs://*) echo "$STORE/${1#gs://}" ;; *) echo "$1" ;; esac; }\n'
            'case "$2" in cp) to="$(local_path "$4")"; mkdir -p "$(dirname "$to")"; cp "$(local_path "$3")" "$to" ;;\n'
            '  rm) rm "$(local_path "$3")" ;;\n'
            '  objects) [ -z "${NO_LIST:-}" ] || exit 1\n'
            '    find "$STORE/state" -type f -printf "%P\\n" 2>/dev/null || true ;;\n'
            "esac\n",
        )
        self.write("plans/one.tfplan", "plan")

    def plans(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        return self.run_script("gcp/scripts/plans.sh", *args, STORE=str(self.root / "store"), **{**BASE, **env})

    def saved(self) -> str:
        result = self.plans("save", "plans", "deploy")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("preview_run: 11\n", result.stdout)
        found = re.search(r"plan_digest: ([0-9a-f]{64})\n", result.stdout)
        assert found
        return found.group(1)

    def get(self, digest: str, purpose: str = "deploy", **env: str) -> subprocess.CompletedProcess[str]:
        values = {"PREVIEW_RUN": "11", "PLAN_DIGEST": digest, "GITHUB_RUN_ID": "12", **env}
        return self.plans("get", "received", purpose, **values)

    def test_the_second_run_gets_the_plans_of_the_first(self) -> None:
        digest = self.saved()
        result = self.get(digest)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "received/one.tfplan").read_text(encoding="utf-8"), "plan")
        self.assertEqual(self.plans("delete", PREVIEW_RUN="11").returncode, 0)
        self.assertIn("already used", self.get(digest).stderr)

    def test_anything_that_does_not_match_stops(self) -> None:
        digest = self.saved()
        for expected, result in (
            ("another commit", self.get(digest, GITHUB_SHA="b" * 40)),
            ("another purpose", self.get(digest, purpose="destroy")),
            ("not the ones", self.get("0" * 64)),
            ("plan_digest must", self.get("")),
            ("preview_run must", self.get(digest, PREVIEW_RUN="../11")),
            ("has no plans", self.get(digest, PREVIEW_RUN="10")),
        ):
            with self.subTest(expected=expected):
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(expected, result.stderr)
        # The same file offered as the preview of another environment or run
        plans = (self.root / "store/state/repo/dev/_plans/11.tar").read_bytes()
        for path in ("prod/_plans/11.tar", "dev/_plans/10.tar"):
            copy = self.write(f"store/state/repo/{path}", "")
            copy.write_bytes(plans)
        self.assertIn("another environment", self.get(digest, ENVIRONMENT="prod").stderr)
        self.assertIn("another run", self.get(digest, PREVIEW_RUN="10").stderr)

    def test_only_the_last_preview_stays(self) -> None:
        others = ("dev/one/default.tfstate", "dev/_plans/note.txt", "dev/apps/_plans/3.tar", "prod/_plans/9.tar")
        for path in ("dev/_plans/9.tar", "dev/_plans/10.tar", *others):
            self.write(f"store/state/repo/{path}", "x")
        self.assertNotEqual(self.plans("save", "plans", "deploy", NO_LIST="1").returncode, 0)
        self.saved()
        folder = self.root / "store/state/repo"
        found = {str(path.relative_to(folder)) for path in folder.rglob("*") if path.is_file()}
        self.assertEqual(found, {"dev/_plans/11.tar", *others})

    def test_without_plans_nothing_is_saved(self) -> None:
        (self.root / "plans/one.tfplan").unlink()
        self.assertIn("No plan to apply", self.plans("save", "plans", "deploy").stdout)
        self.assertEqual(list((self.root / "store").iterdir()), [])
