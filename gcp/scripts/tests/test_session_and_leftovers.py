from __future__ import annotations

import json
import subprocess
from urllib.parse import quote

from script_case import REPO, ScriptCase

PROVIDER = "projects/1/locations/global/workloadIdentityPools/pool/providers/github"
CONF = "# comment\ngone|topics|none|topics --all\nkept|keys|per version|keys --list\n"


class SessionTest(ScriptCase):
    def session(self, **env: str) -> subprocess.CompletedProcess[str]:
        self.stub("gcloud", 'echo "$*" >>"$CALLS"\n')
        base = {
            "GCP_WIF_PROVIDER": PROVIDER,
            "SERVICE_ACCOUNT": "deploy@example.com",
            "ACTIONS_ID_TOKEN_REQUEST_URL": "https://runner.example.invalid/token?v=1",
            "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "request-value",
            "RUNNER_TEMP": str(self.root),
            "GITHUB_ENV": str(self.root / "env"),
            "CALLS": str(self.root / "calls"),
        }
        return self.run_script("gcp/scripts/session.sh", **{**base, **env})

    def test_the_credential_is_the_identity_of_the_job(self) -> None:
        result = self.session()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("request-value", result.stdout + result.stderr + (self.root / "calls").read_text("utf-8"))
        path = self.root / "google-session.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        document = json.loads(path.read_text("utf-8"))
        self.assertEqual(document["type"], "external_account")
        self.assertEqual(document["audience"], f"//iam.googleapis.com/{PROVIDER}")
        self.assertIn("/deploy@example.com:generateAccessToken", document["service_account_impersonation_url"])
        source = document["credential_source"]
        audience = quote(f"https://iam.googleapis.com/{PROVIDER}", safe="")
        self.assertEqual(source["url"], f"https://runner.example.invalid/token?v=1&audience={audience}")
        self.assertEqual(source["headers"], {"Authorization": "Bearer request-value"})
        self.assertNotIn("private_key", str(document))
        self.assertEqual((self.root / "env").read_text("utf-8"), f"GOOGLE_APPLICATION_CREDENTIALS={path}\n")

    def test_a_wrong_provider_or_a_job_without_permission_stops(self) -> None:
        self.assertNotEqual(self.session(GCP_WIF_PROVIDER="pool/github").returncode, 0)
        self.assertIn("id-token: write", self.session(ACTIONS_ID_TOKEN_REQUEST_URL="").stderr)


class LeftoversTest(ScriptCase):
    def leftovers(self) -> subprocess.CompletedProcess[str]:
        conf = str(self.write("conf", CONF))
        return self.run_script("gcp/scripts/leftovers.sh", GCP_PROJECT_ID="p", LEFTOVERS_CONF=conf)

    def test_kept_items_are_named_and_do_not_fail(self) -> None:
        self.stub("gcloud", '[ "$1" = topics ] || echo "$1-a"\n')
        result = self.leftovers()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("none: topics", result.stdout)
        self.assertIn("kept on purpose: keys (cost: per version)\n  - keys-a", result.stdout)

    def test_a_leftover_or_a_failed_check_fails(self) -> None:
        for body, expected in (("echo x\n", "LEFTOVER: topics"), ("exit 1\n", "NOT CHECKED: topics")):
            self.stub("gcloud", body)
            result = self.leftovers()
            self.assertEqual(result.returncode, 1)
            self.assertIn(expected, result.stdout)

    def test_the_history_and_the_keys_are_kept_and_nothing_foreign_is_listed(self) -> None:
        rows = [line.split("|") for line in (REPO / "gcp/scripts/leftovers.conf").read_text("utf-8").splitlines()]
        rows = [row for row in rows if not row[0].startswith("#")]
        kept = " ".join(row[3] for row in rows if row[0] == "kept")
        self.assertIn("firestore databases", kept)
        self.assertIn("kms keyrings", kept)
        # Every kind of resource that the removal deletes and that has a name of its own
        gone = sorted(row[3].partition(" list ")[0] for row in rows if row[0] == "gone")
        self.assertEqual(gone, ["artifacts repositories", "monitoring policies", "pubsub subscriptions",
                                "pubsub topics", "secrets", "storage buckets"])  # fmt: skip
        for row in rows:
            self.assertIn("oecalc", row[3])
            self.assertIn(" list ", row[3])
