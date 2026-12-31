"""Record a release of one application in the configuration repository (spec 003, task M4.5; prod: task M5.2).

    python scripts/release_record.py --env dev --app calculator --mode release|disable --workdir <clone>

Inputs from the environment: IMAGE_DIGEST and CHART_REVISION (mode release), GITHUB_RUN_ID (named in the commit
message), GITOPS_TOKEN (optional; used only through a Git credential helper that reads the variable when Git asks, so
it is never in a command line, a URL, a log or an error message). The folder `--workdir` is a clone of the
configuration repository of the environment (`nubesegura-gitops-dev` or `nubesegura-gitops-prod`).

The script writes only `apps/<app>/release.yaml` (image digest, chart commit and the `enabled` flag), makes one commit
with the trailer `Release-App: <app>` and pushes it (one rebase and retry on a non-fast-forward; a push that fails
leaves the clone as it was before the commit, so a rerun cannot report success). Mode release sets `enabled: true`;
mode disable sets `enabled: false` and keeps the rest, which makes Argo CD prune the application (the first step of
its destroy); with no file there is nothing to disable. Equal values: no commit, exit 0 and the word "unchanged". It
prints the commit id of the configuration repository as `config-commit <sha>` (and writes `config_commit=<sha>` to
GITHUB_OUTPUT when set). Every error line passes the redaction filter; the other lines hold only a path, a commit
id, an address or a fixed phrase.

dev commits directly to the branch of the clone. prod (requirement 5.2) never writes to the base branch: the commit goes
to a new branch `release/<app>-<run id>-<attempt>` and the script opens a pull request against `main` (the clone
must be on it) with the GitHub REST API (token from GITOPS_TOKEN, required for prod). The script never merges: a person
reviews and merges. While a release pull request of the app is open, a new one is refused; if the API fails after
the push, the pushed branch is deleted (or named in the error). Redirects are never followed. It prints
`config-pr <url>` (and writes `config_pr=<url>` to GITHUB_OUTPUT when set).

Standard library plus the git command line.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from redaction import redact

ENVIRONMENTS = ("dev", "prod")
MODES = ("release", "disable")
APP = re.compile(r"[a-z][a-z0-9-]{1,40}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
REVISION = re.compile(r"[0-9a-f]{40}")
RUN_ID = re.compile(r"[A-Za-z0-9._-]{1,40}")
KEY_LINE = re.compile(r'^(imageDigest|chartRevision): "([^"\n]*)"$|^(enabled): (true|false)$')
HEADER = (
    "# Recorded by the deployment pipeline; do not edit by hand.\n"
    "# The digest and the commit are quoted: an unquoted commit made of digits would be read as a number.\n"
)
TOKEN_VARIABLE = "GITOPS_TOKEN"  # noqa: S105 - the name of the variable, not a value
GITHUB_HOST = "https://github.com"
API_BASE = "https://api.github.com"
API_TIMEOUT_SECONDS = 30
REMOTE_SLUG = re.compile(r"github\.com[/:]([A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)(?:\.git)?/?$")
ATTEMPT = re.compile(r"[0-9]{1,3}")
CREDENTIAL_HELPER = '!f() { echo "username=x-access-token"; echo "password=${GITOPS_TOKEN}"; }; f'
COMMIT_IDENTITY = ("-c", "user.name=calculator-deploy", "-c", "user.email=calculator-deploy@users.noreply.github.com")
NON_FAST_FORWARD = ("non-fast-forward", "fetch first")
GIT_TIMEOUT_SECONDS = 120
PROD_BASE_BRANCH = "main"


class RecordError(Exception):
    """A refusal or failure; the message never holds a secret."""


def scrub(text: str) -> str:
    token = os.environ.get(TOKEN_VARIABLE, "")
    if token:
        text = text.replace(token, "***")
    return redact(text)


def credential_options() -> list[str]:
    """Reset every inherited helper, then answer with the token for the GitHub host only."""
    return ["-c", "credential.helper=", "-c", f"credential.{GITHUB_HOST}.helper={CREDENTIAL_HELPER}"]


def git(workdir: Path, *args: str, check: bool = True, remote: bool = False) -> subprocess.CompletedProcess[str]:
    """Run git in the clone. Network commands get the credential helper; no token ever enters the arguments."""
    command = ["git", "-C", str(workdir)]
    if remote and os.environ.get(TOKEN_VARIABLE):
        command += credential_options()
    command += [*COMMIT_IDENTITY, *args]
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        result = subprocess.run(  # noqa: S603 - fixed git arguments
            command, capture_output=True, text=True, encoding="utf-8", env=env, timeout=GIT_TIMEOUT_SECONDS, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise RecordError(f"git {args[0]} timed out") from exc
    if check and result.returncode != 0:
        raise RecordError(f"git {args[0]} failed: {scrub(result.stderr.strip() or result.stdout.strip())}")
    return result


def read_changes(mode: str) -> dict[str, str]:
    """The values this mode writes, validated before anything changes."""
    if mode == "disable":
        return {"enabled": "false"}
    digest = os.environ.get("IMAGE_DIGEST", "")
    revision = os.environ.get("CHART_REVISION", "")
    if not DIGEST.fullmatch(digest):
        raise RecordError("IMAGE_DIGEST must be sha256: followed by 64 lower-case hex digits")
    if not REVISION.fullmatch(revision):
        raise RecordError("CHART_REVISION must be a full commit id of 40 lower-case hex digits")
    return {"imageDigest": digest, "chartRevision": revision, "enabled": "true"}


def check_target(env: str, app: str) -> None:
    if env == "prod" and not os.environ.get(TOKEN_VARIABLE):
        raise RecordError(f"{TOKEN_VARIABLE} is required for prod: the pull request is opened with it")
    if not APP.fullmatch(app):
        raise RecordError("the application name has an unexpected format")


def check_run_id() -> str:
    run_id = os.environ.get("GITHUB_RUN_ID", "manual")
    if not RUN_ID.fullmatch(run_id):
        raise RecordError("GITHUB_RUN_ID has an unexpected format")
    return run_id


def check_workdir(workdir: Path, app: str) -> str:
    """The branch to push; refuses a staged change outside apps/<app>/."""
    if git(workdir, "rev-parse", "--git-dir", check=False).returncode != 0:
        raise RecordError(f"{workdir.name} is not a Git repository")
    for name in git(workdir, "diff", "--cached", "--name-only").stdout.splitlines():
        if not name.startswith(f"apps/{app}/"):
            raise RecordError(f"a staged change outside apps/{app}/ is not allowed: {name}")
    branch = git(workdir, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if branch == "HEAD":
        raise RecordError("the clone is on a detached HEAD")
    return branch


def render(values: dict[str, str]) -> str:
    lines = [HEADER]
    for key in ("imageDigest", "chartRevision"):
        if key in values:
            lines.append(f'{key}: "{values[key]}"\n')
    lines.append(f"enabled: {values['enabled']}\n")
    return "".join(lines)


def read_values(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    found = (KEY_LINE.match(line) for line in path.read_text(encoding="utf-8").splitlines())
    return {(match[1] or match[3]): (match[2] if match[1] else match[4]) for match in found if match}


def write_values(workdir: Path, app: str, changes: dict[str, str]) -> Path:
    path = workdir / "apps" / app / "release.yaml"
    if path.parent.is_symlink() or path.is_symlink() or (workdir / "apps").is_symlink():
        raise RecordError(f"apps, apps/{app} and release.yaml must not be symbolic links")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render({**read_values(path), **changes}), encoding="utf-8", newline="\n")
    return path


def head_commit(workdir: Path) -> str:
    return git(workdir, "rev-parse", "HEAD").stdout.strip()


def push(workdir: Path, branch: str) -> None:
    refspec = f"HEAD:refs/heads/{branch}"
    result = git(workdir, "push", "origin", refspec, check=False, remote=True)
    if result.returncode == 0:
        return
    if not any(marker in result.stderr for marker in NON_FAST_FORWARD):
        raise RecordError(f"git push was rejected: {scrub(result.stderr.strip())}")
    git(workdir, "fetch", "origin", branch, remote=True)
    if git(workdir, "rebase", f"origin/{branch}", check=False).returncode != 0:
        git(workdir, "rebase", "--abort", check=False)
        raise RecordError("git push failed: the rebase onto the remote branch conflicts")
    retry = git(workdir, "push", "origin", refspec, check=False, remote=True)
    if retry.returncode != 0:
        raise RecordError(f"git push failed after one rebase: {scrub(retry.stderr.strip())}")


def repository_slug(workdir: Path) -> str:
    """`owner/name` of the configuration repository, read from the origin address (no credentials in it)."""
    url = git(workdir, "remote", "get-url", "origin").stdout.strip()
    match = REMOTE_SLUG.search(url)
    if not match:
        raise RecordError("the origin of the clone is not a GitHub repository")
    return match[1]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the request carries the token and must not travel to another address."""

    def redirect_request(
        self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> urllib.request.Request | None:
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def call_api(path: str, payload: dict[str, str] | None = None) -> Any:
    """One GitHub REST API call (token header only; GET without a payload, POST with one); returns the JSON answer."""
    request = urllib.request.Request(  # noqa: S310 - fixed https API address
        f"{API_BASE}/repos/{path}",
        data=json.dumps(payload).encode("utf-8") if payload is not None else None,
        method="POST" if payload is not None else "GET",
        headers={
            "Authorization": f"Bearer {os.environ[TOKEN_VARIABLE]}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
            "User-Agent": "calculator-release-record",
        },
    )
    try:
        with OPENER.open(request, timeout=API_TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RecordError(f"the pull request API refused the call (HTTP {exc.code})") from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise RecordError("the pull request could not be opened: no valid answer from the API") from exc


def refuse_open_release_pull_request(slug: str, app: str) -> None:
    """A rerun or a second push must not stack a second pull request on the same file while one waits for review.

    Reads one page, newest first (100 entries): a release pull request is recent, so it is on that page.
    """
    pulls = call_api(f"{slug}/pulls?state=open&sort=created&direction=desc&per_page=100")
    # The whole name, not a prefix: the name of one application may start like another (calculator, calculator-gke)
    own = re.compile(rf"release/{re.escape(app)}-(?:[0-9]+|manual)-[0-9]{{1,3}}")
    for pull in pulls if isinstance(pulls, list) else []:
        head = pull.get("head", {}).get("ref", "") if isinstance(pull, dict) else ""
        if own.fullmatch(head):
            raise RecordError(
                f"a release pull request of {app} is still open ({pull.get('html_url')}): merge or close it"
            )


def open_pull_request(slug: str, head: str, base: str, title: str, body: str) -> str:
    """Create the pull request and return its address. Never merges."""
    answer = call_api(f"{slug}/pulls", {"title": title, "head": head, "base": base, "body": body})
    url = answer.get("html_url") if isinstance(answer, dict) else None
    if not isinstance(url, str) or not url.startswith("https://"):
        raise RecordError("the API answer has no pull request address")
    return url


def release_branch(app: str, run_id: str) -> str:
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    if not ATTEMPT.fullmatch(attempt):
        raise RecordError("GITHUB_RUN_ATTEMPT has an unexpected format")
    return f"release/{app}-{run_id}-{attempt}"


def open_for_pushed_branch(workdir: Path, slug: str, branch: str, base: str, message: str, app: str) -> str:
    """Open the pull request for a branch that is already pushed; when that fails, delete the branch (best effort)."""
    title = message.split("\n", maxsplit=1)[0]
    try:
        return open_pull_request(slug, branch, base, title, f"Release record of {app}; review and merge by hand.")
    except RecordError as exc:
        deleted = git(workdir, "push", "origin", "--delete", branch, check=False, remote=True).returncode == 0
        hint = "" if deleted else f" (the branch {branch} stays in the remote: delete it by hand)"
        raise RecordError(f"{exc}{hint}") from exc


def propose(workdir: Path, base: str, branch: str, message: str, relative: str, app: str) -> None:
    """prod: commit on a new branch, push only that branch, open the pull request. The base branch is never pushed."""
    slug = repository_slug(workdir)
    git(workdir, "checkout", "-q", "-b", branch)
    try:
        git(workdir, "commit", "--only", "-m", message, "--", relative)
        git(workdir, "push", "origin", f"HEAD:refs/heads/{branch}", remote=True)
        url = open_for_pushed_branch(workdir, slug, branch, base, message, app)
    except RecordError:
        git(workdir, "checkout", "-q", base)
        git(workdir, "branch", "-q", "-D", branch, check=False)
        git(workdir, "reset", "--quiet", "--", relative, check=False)
        raise
    git(workdir, "checkout", "-q", base)
    git(workdir, "branch", "-q", "-D", branch, check=False)
    print(f"config-pr {url}")
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"config_pr={url}\n")


def announce(commit: str) -> None:
    print(f"config-commit {commit}")
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"config_commit={commit}\n")


def record(env: str, app: str, mode: str, workdir: Path) -> None:
    check_target(env, app)
    changes = read_changes(mode)
    run_id = check_run_id()
    branch = check_workdir(workdir, app)
    if env == "prod" and branch != PROD_BASE_BRANCH:
        raise RecordError(f"prod records are proposed against {PROD_BASE_BRANCH}; the clone is on {branch}")
    if env == "prod":
        refuse_open_release_pull_request(repository_slug(workdir), app)
    relative = f"apps/{app}/release.yaml"
    if mode == "disable" and not (workdir / relative).is_file():
        print(f"nothing to disable: {relative} does not exist, no commit")
        announce(head_commit(workdir))
        return
    write_values(workdir, app, changes)
    git(workdir, "add", "--", relative)
    if git(workdir, "diff", "--cached", "--quiet", "--", relative, check=False).returncode == 0:
        print(f"unchanged: {relative} already holds these values, no commit")
        announce(head_commit(workdir))
        return
    subject = f"release {changes['chartRevision'][:7]}" if mode == "release" else "disable the application"
    message = f"Record {subject} of {app} for {env} (run {run_id})\n\nRelease-App: {app}"
    if env == "prod":
        propose(workdir, branch, release_branch(app, run_id), message, relative, app)
        return
    before = head_commit(workdir)
    git(workdir, "commit", "--only", "-m", message, "--", relative)
    try:
        push(workdir, branch)
    except RecordError:
        git(workdir, "reset", "--soft", before)
        git(workdir, "reset", "--quiet", "--", relative)
        raise
    print(f"recorded {mode} in {relative}")
    announce(head_commit(workdir))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0] if __doc__ else None)
    parser.add_argument("--env", required=True, choices=ENVIRONMENTS)
    parser.add_argument("--app", required=True)
    parser.add_argument("--mode", required=True, choices=MODES)
    parser.add_argument("--workdir", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        record(args.env, args.app, args.mode, args.workdir)
    except RecordError as exc:
        print(f"release_record: {scrub(str(exc))}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
