from __future__ import annotations

import json
import subprocess
from typing import Any

from script_case import REPO, ScriptCase

PROTECTED = "google_container_cluster google_storage_bucket"


def plan(*changes: tuple[str, list[str]]) -> dict[str, Any]:
    return {
        "format_version": "1.2",
        "resource_changes": [
            {
                "address": f"{kind}.this",
                "mode": "managed",
                "type": kind,
                "change": {"actions": actions, "before": {"a": 1}, "after": {"a": 2}},
            }
            for kind, actions in changes
        ],
    }


def guard(document: Any, protected: str = PROTECTED) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["jq", "-nr", "--arg", "protected", protected, "-f", str(REPO / "gcp/scripts/plan_guard.jq")],
        input=document if isinstance(document, str) else json.dumps(document),
        capture_output=True,
        text=True,
        check=False,
    )


class PlanGuardTest(ScriptCase):
    def test_accepted(self) -> None:
        for document, expected in (
            (plan(("google_container_cluster", ["create"])), "create google_container_cluster.this"),
            (plan(("google_container_cluster", ["update"])), "update google_container_cluster.this (a)"),
            (plan(("google_pubsub_topic", ["delete"])), "delete google_pubsub_topic.this"),
            (plan(("google_container_cluster", ["no-op"])), "no changes"),
            (plan(), "no changes"),
        ):
            with self.subTest(expected=expected):
                result = guard(document)
                self.assertEqual((result.returncode, result.stdout.strip()), (0, expected))

    def test_refused(self) -> None:
        for actions in (["delete"], ["delete", "create"], ["create", "delete"], ["forget"], ["create", "forget"]):
            with self.subTest(actions=actions):
                result = guard(plan(("google_pubsub_topic", ["create"]), ("google_storage_bucket", actions)))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("google_storage_bucket.this", result.stderr)

    def test_anything_that_is_not_a_plan_is_refused(self) -> None:
        for document in ("", "{}", "text", {**plan(), "errored": True}):
            with self.subTest(document=document):
                self.assertNotEqual(guard(document).returncode, 0)
        self.assertNotEqual(guard(plan(), protected="").returncode, 0)


class SourceGuardTest(ScriptCase):
    def check(self, path: str, source: str) -> int:
        self.write(path, f'module "x" {{\n  source = "{source}"\n}}\n')
        return self.run_script("gcp/scripts/source_guard.sh").returncode

    def test_sources(self) -> None:
        tf = "gcp/terraform/components/a/main.tf"
        hcl = "gcp/terraform/environments/common/a.hcl"
        block = "git::https://github.com/o/r.git//blocks/gcp-x"
        for path, source, accepted in (
            (tf, block + "?ref=v1.2.3", True),
            (tf, block + "?ref=" + "a" * 40, True),
            (tf, block + "?ref=main", False),
            (tf, block, False),
            (tf, "../b", True),
            (tf, "../../blocks/gcp-x", False),
            (tf, "../../../../../other/blocks/gcp-x", False),
            (tf, "/other/blocks/gcp-x", False),
            (hcl, "${get_repo_root()}/gcp/terraform/components/a", True),
            (hcl, "${get_repo_root()}/../other/blocks/gcp-x", False),
        ):
            with self.subTest(source=source):
                self.assertEqual(self.check(path, source) == 0, accepted)
                (self.root / path).unlink()
