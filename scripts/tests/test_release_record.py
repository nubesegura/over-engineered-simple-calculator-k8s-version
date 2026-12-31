"""Tests of scripts/release_record.py (tasks I4.2, M4.5) against local bare Git repositories: no network, no token."""

from __future__ import annotations

import io
import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
import release_record as rr

DIGEST = "sha256:" + "a" * 64
OTHER_DIGEST = "sha256:" + "b" * 64
REVISION = "1" * 40
OTHER_REVISION = "2" * 40
FAKE_TOKEN = "ghs_FAKE_TOKEN_VALUE_0123456789"  # noqa: S105 - fictitious value that the tests look for in the output


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(  # noqa: S603, S607 - fixed git arguments in a temporary folder
        ["git", "-C", str(cwd), "-c", "user.name=test", "-c", "user.email=test@example.invalid", *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


@pytest.fixture
def remote(tmp_path: Path) -> Path:
    """A bare configuration repository with a main branch that already holds the record of another application."""
    bare = tmp_path / "config.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)  # noqa: S603, S607
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", str(bare), str(seed)], check=True, capture_output=True)  # noqa: S603, S607
    (seed / "apps" / "todo").mkdir(parents=True)
    (seed / "apps" / "todo" / "release.yaml").write_text('imageDigest: "x"\nenabled: true\n', encoding="utf-8")
    git(seed, "add", "-A")
    git(seed, "commit", "-m", "seed")
    git(seed, "push", "origin", "HEAD:main")
    return bare


@pytest.fixture
def workdir(tmp_path: Path, remote: Path) -> Path:
    clone = tmp_path / "work"
    subprocess.run(["git", "clone", str(remote), str(clone)], check=True, capture_output=True)  # noqa: S603, S607
    return clone


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "IMAGE_DIGEST",
        "CHART_REVISION",
        "GITHUB_REF_NAME",
        "GITHUB_REF",
        "GITHUB_RUN_ID",
        "GITOPS_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GITHUB_REF_NAME", "develop")
    monkeypatch.setenv("GITHUB_RUN_ID", "4242")


def release_env(monkeypatch: pytest.MonkeyPatch, digest: str = DIGEST, revision: str = REVISION) -> None:
    monkeypatch.setenv("IMAGE_DIGEST", digest)
    monkeypatch.setenv("CHART_REVISION", revision)


def run(workdir: Path, env: str = "dev", mode: str = "release", app: str = "calculator") -> int:
    return rr.main(["--env", env, "--app", app, "--mode", mode, "--workdir", str(workdir)])


def remote_head(remote: Path) -> str:
    return git(remote, "rev-parse", "main")


def files_of_head(remote: Path) -> list[str]:
    return git(remote, "show", "--name-only", "--format=", "main").splitlines()


def test_a_valid_release_creates_one_commit_touching_only_the_application_file(
    workdir: Path, remote: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    release_env(monkeypatch)
    before = git(remote, "rev-list", "--count", "main")
    assert run(workdir) == 0
    assert int(git(remote, "rev-list", "--count", "main")) == int(before) + 1
    assert files_of_head(remote) == ["apps/calculator/release.yaml"]
    text = git(remote, "show", "main:apps/calculator/release.yaml")
    assert f'imageDigest: "{DIGEST}"' in text
    assert f'chartRevision: "{REVISION}"' in text
    assert "enabled: true" in text
    message = git(remote, "log", "-1", "--format=%s", "main")
    assert "dev" in message and REVISION[:7] in message and "4242" in message
    assert git(remote, "log", "-1", "--format=%b", "main").strip() == "Release-App: calculator"
    assert capsys.readouterr().out.strip().splitlines()[-1] == f"config-commit {remote_head(remote)}"


def test_the_commit_id_goes_to_the_github_output_file(
    workdir: Path, remote: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    release_env(monkeypatch)
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert run(workdir) == 0
    assert output.read_text(encoding="utf-8") == f"config_commit={remote_head(remote)}\n"


@pytest.mark.parametrize(
    "digest", ["sha256:" + "a" * 63, "sha256:" + "A" * 64, "a" * 64, "sha256:" + "g" * 64, DIGEST + "\n;rm"]
)
def test_an_invalid_digest_is_refused_with_no_commit(
    workdir: Path, remote: Path, monkeypatch: pytest.MonkeyPatch, digest: str
) -> None:
    release_env(monkeypatch, digest=digest)
    before = remote_head(remote)
    assert run(workdir) == 1
    assert remote_head(remote) == before
    assert not (workdir / "apps" / "calculator").exists()


@pytest.mark.parametrize("revision", ["abc1234", "1" * 39, "1" * 41, "G" * 40, "main"])
def test_a_short_or_malformed_commit_is_refused(
    workdir: Path, remote: Path, monkeypatch: pytest.MonkeyPatch, revision: str
) -> None:
    release_env(monkeypatch, revision=revision)
    before = remote_head(remote)
    assert run(workdir) == 1
    assert remote_head(remote) == before


def test_equal_values_create_no_commit_and_say_unchanged(
    workdir: Path, remote: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    release_env(monkeypatch)
    assert run(workdir) == 0
    git(workdir, "pull", "--ff-only")
    capsys.readouterr()
    head = remote_head(remote)
    assert run(workdir) == 0
    assert remote_head(remote) == head
    out = capsys.readouterr().out
    assert "unchanged" in out
    assert f"config-commit {head}" in out


def test_a_non_fast_forward_push_is_rebased_and_retried_once(
    tmp_path: Path, workdir: Path, remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "other"
    subprocess.run(["git", "clone", str(remote), str(other)], check=True, capture_output=True)  # noqa: S603, S607
    (other / "note.txt").write_text("concurrent\n", encoding="utf-8")
    git(other, "add", "-A")
    git(other, "commit", "-m", "concurrent")
    git(other, "push", "origin", "HEAD:main")
    release_env(monkeypatch)
    assert run(workdir) == 0
    assert git(remote, "show", "main:note.txt") == "concurrent"
    assert "apps/calculator/release.yaml" in git(remote, "ls-tree", "-r", "--name-only", "main")


def test_a_rejected_push_fails_and_leaves_the_remote_unchanged(
    workdir: Path, remote: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hook = remote / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho rejected by policy >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    release_env(monkeypatch)
    monkeypatch.setenv("GITOPS_TOKEN", FAKE_TOKEN)
    before = remote_head(remote)
    assert run(workdir) == 1
    assert remote_head(remote) == before
    captured = capsys.readouterr()
    assert "push" in captured.err
    assert FAKE_TOKEN not in captured.out + captured.err


def test_the_token_never_reaches_a_command_line_or_the_output(
    workdir: Path, remote: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    release_env(monkeypatch)
    monkeypatch.setenv("GITOPS_TOKEN", FAKE_TOKEN)
    seen: list[list[str]] = []
    real = subprocess.run

    def spy(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(command)
        return real(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)
    assert run(workdir) == 0
    assert any("credential.helper" in " ".join(command) for command in seen if "push" in command)
    assert all(FAKE_TOKEN not in part for command in seen for part in command)
    captured = capsys.readouterr()
    assert FAKE_TOKEN not in captured.out + captured.err


def test_a_workdir_that_is_not_a_repository_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    release_env(monkeypatch)
    folder = tmp_path / "empty"
    folder.mkdir()
    assert run(folder) == 1
    assert "not a Git repository" in capsys.readouterr().err


def test_a_bad_run_id_is_refused(workdir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    release_env(monkeypatch)
    monkeypatch.setenv("GITHUB_RUN_ID", "12 34")
    assert run(workdir) == 1


def reject_pushes(remote: Path) -> Path:
    hook = remote / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho rejected by policy >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    return hook


def test_a_rerun_after_a_rejected_push_does_not_report_success(
    workdir: Path, remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hook = reject_pushes(remote)
    release_env(monkeypatch)
    start = git(workdir, "rev-parse", "HEAD")
    assert run(workdir) == 1
    assert git(workdir, "rev-parse", "HEAD") == start
    assert run(workdir) == 1
    hook.unlink()
    assert run(workdir) == 0
    assert git(remote, "rev-parse", "main") == git(workdir, "rev-parse", "HEAD")
    assert files_of_head(remote) == ["apps/calculator/release.yaml"]


def test_a_rebase_conflict_fails_clearly_and_resets_the_clone(
    tmp_path: Path, workdir: Path, remote: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    release_env(monkeypatch)
    other = tmp_path / "other"
    subprocess.run(["git", "clone", str(remote), str(other)], check=True, capture_output=True)  # noqa: S603, S607
    monkeypatch.setenv("IMAGE_DIGEST", OTHER_DIGEST)
    assert run(other) == 0
    monkeypatch.setenv("IMAGE_DIGEST", DIGEST)
    start = git(workdir, "rev-parse", "HEAD")
    capsys.readouterr()
    assert run(workdir) == 1
    assert "conflicts" in capsys.readouterr().err
    assert git(workdir, "rev-parse", "HEAD") == start


def test_the_credential_helper_hands_the_token_to_git_for_github_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITOPS_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "none"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    def fill(host: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603, S607 - fixed git arguments
            ["git", *rr.credential_options(), "credential", "fill"],
            input=f"protocol=https\nhost={host}\n\n",
            capture_output=True,
            text=True,
            check=False,
        )

    allowed = fill("github.com")
    assert allowed.returncode == 0
    assert "username=x-access-token" in allowed.stdout
    assert f"password={FAKE_TOKEN}" in allowed.stdout
    other = fill("example.invalid")
    assert other.returncode != 0
    assert FAKE_TOKEN not in other.stdout + other.stderr


def test_a_staged_change_outside_the_application_folder_is_refused(
    workdir: Path, remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release_env(monkeypatch)
    (workdir / "apps" / "todo" / "release.yaml").write_text("changed: true\n", encoding="utf-8")
    git(workdir, "add", "apps/todo/release.yaml")
    before = remote_head(remote)
    assert run(workdir) == 1
    assert remote_head(remote) == before


def test_a_run_never_changes_the_folder_of_another_application(
    workdir: Path, remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release_env(monkeypatch)
    other_before = git(remote, "show", "main:apps/todo/release.yaml")
    assert run(workdir) == 0
    assert git(remote, "show", "main:apps/todo/release.yaml") == other_before


@pytest.mark.parametrize("app", ["", "Calculator", "../todo", "a b", "apps/todo", "x", "9lead", "a" * 60])
def test_an_application_name_that_could_leave_its_folder_is_refused(
    workdir: Path, remote: Path, monkeypatch: pytest.MonkeyPatch, app: str
) -> None:
    release_env(monkeypatch)
    before = remote_head(remote)
    assert run(workdir, app=app) == 1
    assert remote_head(remote) == before
    assert git(remote, "ls-tree", "-r", "--name-only", "main").splitlines() == ["apps/todo/release.yaml"]


def branches(remote: Path) -> list[str]:
    return git(remote, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines()


class FakeApi:
    """Stands for the GitHub REST API: records each request, answers like a created pull request."""

    def __init__(self, status: int = 201) -> None:
        self.status = status
        self.requests: list[Any] = []
        self.reads: list[Any] = []
        self.open_pulls: list[dict[str, Any]] = []
        self.failure: Exception | None = None
        self.answer: bytes = json.dumps({"html_url": "https://github.com/acme/gitops-prod/pull/7"}).encode("utf-8")

    def open(self, request: Any, timeout: float = 0) -> Any:
        if request.get_method() == "GET":
            self.reads.append(request)
            return _Response(json.dumps(self.open_pulls).encode("utf-8"))
        self.requests.append(request)
        if self.failure is not None:
            raise self.failure
        if self.status != 201:
            raise urllib.error.HTTPError(request.full_url, self.status, "refused", None, None)  # type: ignore[arg-type]
        return _Response(self.answer)


class _Response(io.BytesIO):
    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    fake = FakeApi()
    monkeypatch.setattr(rr, "OPENER", fake)
    return fake


@pytest.fixture
def prod_workdir(workdir: Path, remote: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A clone whose origin reads as a GitHub address but pushes to the local bare repository."""
    git(workdir, "remote", "set-url", "origin", "https://github.com/acme/gitops-prod.git")
    git(workdir, "remote", "set-url", "--push", "origin", str(remote))
    monkeypatch.setenv("GITOPS_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    release_env(monkeypatch)
    return workdir


def merge_by_hand(clone: Path, remote: Path) -> None:
    """What the reviewer does: fast-forward main to the release branch, then the clone catches up."""
    git(remote, "update-ref", "refs/heads/main", "release/calculator-4242-2")
    git(clone, "fetch", str(remote), "main")
    git(clone, "merge", "-q", "--ff-only", "FETCH_HEAD")


def test_prod_pushes_a_branch_and_opens_a_pull_request_and_leaves_main_alone(
    prod_workdir: Path, remote: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    before = remote_head(remote)
    assert run(prod_workdir, env="prod") == 0
    assert remote_head(remote) == before
    branch = "release/calculator-4242-2"
    assert git(remote, "diff", "--name-only", "main", branch).splitlines() == ["apps/calculator/release.yaml"]
    assert git(remote, "show", f"{branch}:apps/calculator/release.yaml").count(DIGEST) == 1
    (request,) = api.requests
    assert request.full_url == "https://api.github.com/repos/acme/gitops-prod/pulls"
    assert request.get_method() == "POST"
    payload = json.loads(request.data)
    assert payload["head"] == branch and payload["base"] == "main"
    assert "prod" in payload["title"] and REVISION[:7] in payload["title"]
    assert "config-pr https://github.com/acme/gitops-prod/pull/7" in capsys.readouterr().out
    assert git(prod_workdir, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert not (prod_workdir / "apps" / "calculator").exists()


def test_prod_never_merges_and_only_creates_a_pull_request(prod_workdir: Path, api: FakeApi) -> None:
    assert run(prod_workdir, env="prod") == 0
    assert [(r.get_method(), r.full_url.rsplit("/", 1)[-1]) for r in api.requests] == [("POST", "pulls")]
    assert "merge" not in " ".join(r.full_url for r in api.requests)


def test_prod_writes_the_pull_request_address_to_the_github_output_file(
    prod_workdir: Path, api: FakeApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert run(prod_workdir, env="prod") == 0
    assert output.read_text(encoding="utf-8") == "config_pr=https://github.com/acme/gitops-prod/pull/7\n"


def test_prod_with_equal_values_opens_nothing(
    prod_workdir: Path, remote: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(prod_workdir, env="prod") == 0
    merge_by_hand(prod_workdir, remote)
    api.requests.clear()
    assert run(prod_workdir, env="prod") == 0
    assert api.requests == []
    assert "unchanged" in capsys.readouterr().out


def test_prod_without_the_token_is_refused_before_anything_changes(
    prod_workdir: Path, remote: Path, api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITOPS_TOKEN")
    assert run(prod_workdir, env="prod") == 1
    assert api.requests == []
    assert branches(remote) == ["main"]


def test_prod_api_refusal_fails_cleans_the_clone_and_hides_the_token(
    prod_workdir: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.status = 403
    assert run(prod_workdir, env="prod") == 1
    captured = capsys.readouterr()
    assert "HTTP 403" in captured.err and FAKE_TOKEN not in captured.out + captured.err
    assert git(prod_workdir, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert git(prod_workdir, "branch", "--list", "release/*") == ""
    assert git(prod_workdir, "diff", "--cached", "--name-only") == ""


def test_prod_token_is_only_in_the_authorization_header_and_never_printed(
    prod_workdir: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(prod_workdir, env="prod") == 0
    (request,) = api.requests
    assert request.get_header("Authorization") == f"Bearer {FAKE_TOKEN}"
    assert FAKE_TOKEN not in request.full_url and FAKE_TOKEN.encode() not in request.data
    captured = capsys.readouterr()
    assert FAKE_TOKEN not in captured.out + captured.err


def test_prod_with_an_origin_that_is_not_github_is_refused(
    prod_workdir: Path, remote: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    git(prod_workdir, "remote", "set-url", "origin", str(remote))
    assert run(prod_workdir, env="prod") == 1
    assert api.requests == [] and "not a GitHub repository" in capsys.readouterr().err


def test_prod_refuses_a_staged_change_outside_the_application_folder(
    prod_workdir: Path, remote: Path, api: FakeApi
) -> None:
    (prod_workdir / "apps" / "todo" / "release.yaml").write_text("changed: true\n", encoding="utf-8")
    git(prod_workdir, "add", "apps/todo/release.yaml")
    assert run(prod_workdir, env="prod") == 1
    assert api.requests == [] and branches(remote) == ["main"]


@pytest.mark.parametrize("app", ["../todo", "apps/todo", "Calculator"])
def test_prod_refuses_a_path_outside_the_application_folder(
    prod_workdir: Path, remote: Path, api: FakeApi, app: str
) -> None:
    assert run(prod_workdir, env="prod", app=app) == 1
    assert api.requests == [] and branches(remote) == ["main"]


def test_prod_disable_goes_through_a_pull_request_too(
    prod_workdir: Path, remote: Path, api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run(prod_workdir, env="prod") == 0
    merge_by_hand(prod_workdir, remote)
    api.requests.clear()
    monkeypatch.setenv("GITHUB_RUN_ID", "4243")
    assert run(prod_workdir, env="prod", mode="disable") == 0
    assert len(api.requests) == 1 and json.loads(api.requests[0].data)["base"] == "main"
    assert "enabled: false" in git(remote, "show", "release/calculator-4243-2:apps/calculator/release.yaml")


def test_disable_keeps_the_release_and_turns_the_application_off(
    workdir: Path, remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release_env(monkeypatch)
    assert run(workdir) == 0
    git(workdir, "pull", "--ff-only")
    assert run(workdir, mode="disable") == 0
    text = git(remote, "show", "main:apps/calculator/release.yaml")
    assert "enabled: false" in text and "enabled: true" not in text
    assert f'imageDigest: "{DIGEST}"' in text and f'chartRevision: "{REVISION}"' in text
    assert git(remote, "log", "-1", "--format=%b", "main").strip() == "Release-App: calculator"
    assert files_of_head(remote) == ["apps/calculator/release.yaml"]


def test_a_release_after_a_disable_turns_the_application_on_again(
    workdir: Path, remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release_env(monkeypatch)
    assert run(workdir) == 0
    git(workdir, "pull", "--ff-only")
    assert run(workdir, mode="disable") == 0
    git(workdir, "pull", "--ff-only")
    release_env(monkeypatch, digest=OTHER_DIGEST, revision=OTHER_REVISION)
    assert run(workdir) == 0
    text = git(remote, "show", "main:apps/calculator/release.yaml")
    assert "enabled: true" in text and f'imageDigest: "{OTHER_DIGEST}"' in text


def test_disable_without_a_record_makes_no_commit_and_succeeds(
    workdir: Path, remote: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    head = remote_head(remote)
    assert run(workdir, mode="disable") == 0
    assert remote_head(remote) == head
    out = capsys.readouterr().out
    assert "nothing to disable" in out and f"config-commit {head}" in out


def test_disable_twice_says_unchanged(
    workdir: Path, remote: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    release_env(monkeypatch)
    assert run(workdir) == 0
    git(workdir, "pull", "--ff-only")
    assert run(workdir, mode="disable") == 0
    git(workdir, "pull", "--ff-only")
    capsys.readouterr()
    assert run(workdir, mode="disable") == 0
    assert "unchanged" in capsys.readouterr().out


@pytest.mark.parametrize("target", ["apps", "folder", "file"])
def test_a_symbolic_link_for_the_application_folder_or_file_is_refused(
    tmp_path: Path, workdir: Path, remote: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    release_env(monkeypatch)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    if target == "apps":
        (workdir / "apps").rename(tmp_path / "moved")
        (workdir / "apps").symlink_to(elsewhere, target_is_directory=True)
    elif target == "folder":
        (workdir / "apps" / "calculator").symlink_to(elsewhere, target_is_directory=True)
    else:
        (workdir / "apps" / "calculator").mkdir()
        (workdir / "apps" / "calculator" / "release.yaml").symlink_to(elsewhere / "release.yaml")
    before = remote_head(remote)
    assert run(workdir) == 1
    assert remote_head(remote) == before
    assert not (elsewhere / "release.yaml").exists()


def open_pull(app: str, run_id: str) -> dict[str, Any]:
    return {
        "head": {"ref": f"release/{app}-{run_id}-1"},
        "html_url": f"https://github.com/acme/gitops-prod/pull/{run_id}",
    }


def test_prod_with_an_open_release_pull_request_of_the_application_opens_no_second_one(
    prod_workdir: Path, remote: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.open_pulls = [open_pull("calculator", "4100")]
    assert run(prod_workdir, env="prod") == 1
    err = capsys.readouterr().err
    assert "pull/4100" in err
    assert api.requests == [] and branches(remote) == ["main"]
    assert git(prod_workdir, "diff", "--cached", "--name-only") == ""
    assert "state=open" in api.reads[0].full_url
    assert "sort=created&direction=desc" in api.reads[0].full_url


def test_prod_ignores_open_pull_requests_of_other_applications(prod_workdir: Path, api: FakeApi) -> None:
    api.open_pulls = [open_pull("todo", "4100"), {"head": {"ref": "feature/x"}, "html_url": "https://x"}]
    assert run(prod_workdir, env="prod") == 0
    assert len(api.requests) == 1


@pytest.mark.parametrize(
    ("app", "other"),
    [("calculator", "calculator-gke"), ("calculator-gke", "calculator"), ("calculator", "calculator-2")],
)
def test_each_application_sees_only_its_own_release_pull_requests(
    api: FakeApi, monkeypatch: pytest.MonkeyPatch, app: str, other: str
) -> None:
    monkeypatch.setenv("GITOPS_TOKEN", "example-token")
    api.open_pulls = [open_pull(other, "4100"), open_pull(other, "manual")]
    rr.refuse_open_release_pull_request("acme/gitops-prod", app)
    for run_id in ("4101", "manual"):
        api.open_pulls = [open_pull(other, "4100"), open_pull(app, run_id)]
        with pytest.raises(rr.RecordError, match=f"pull/{run_id}"):
            rr.refuse_open_release_pull_request("acme/gitops-prod", app)


def test_prod_deletes_the_pushed_branch_when_the_api_refuses(prod_workdir: Path, remote: Path, api: FakeApi) -> None:
    api.status = 403
    assert run(prod_workdir, env="prod") == 1
    assert branches(remote) == ["main"]


def test_prod_names_the_pushed_branch_when_it_cannot_be_deleted(
    prod_workdir: Path, remote: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    hook = remote / "hooks" / "pre-receive"
    hook.write_text(
        '#!/bin/sh\nwhile read old new ref; do case "$new" in 0000*) echo no delete >&2; exit 1;; esac; done\n',
        encoding="utf-8",
    )
    hook.chmod(0o755)
    api.status = 403
    assert run(prod_workdir, env="prod") == 1
    assert "release/calculator-4242-2" in capsys.readouterr().err
    assert "release/calculator-4242-2" in branches(remote)


@pytest.mark.parametrize("failure", [urllib.error.URLError("unreachable"), TimeoutError("slow")])
def test_prod_api_that_cannot_be_reached_fails_and_cleans_up(
    prod_workdir: Path, remote: Path, api: FakeApi, capsys: pytest.CaptureFixture[str], failure: Exception
) -> None:
    api.failure = failure
    assert run(prod_workdir, env="prod") == 1
    assert "no valid answer" in capsys.readouterr().err
    assert branches(remote) == ["main"]
    assert git(prod_workdir, "branch", "--list", "release/*") == ""


@pytest.mark.parametrize("answer", [b"{}", b"[]", b"not json", b'{"html_url": "http://insecure"}'])
def test_prod_answer_without_a_pull_request_address_fails(
    prod_workdir: Path, remote: Path, api: FakeApi, answer: bytes
) -> None:
    api.answer = answer
    assert run(prod_workdir, env="prod") == 1
    assert branches(remote) == ["main"]


def test_prod_push_to_an_existing_branch_fails_and_keeps_that_branch(
    prod_workdir: Path, remote: Path, api: FakeApi
) -> None:
    seed = prod_workdir.parent / "other"
    subprocess.run(["git", "clone", str(remote), str(seed)], check=True, capture_output=True)  # noqa: S603, S607
    git(seed, "checkout", "-q", "-b", "release/calculator-4242-2")
    (seed / "note.txt").write_text("x", encoding="utf-8")
    git(seed, "add", "note.txt")
    git(seed, "commit", "-m", "someone else")
    git(seed, "push", "origin", "HEAD")
    taken = git(remote, "rev-parse", "release/calculator-4242-2")
    assert run(prod_workdir, env="prod") == 1
    assert api.requests == []
    assert git(remote, "rev-parse", "release/calculator-4242-2") == taken
    assert git(prod_workdir, "branch", "--list", "release/*") == ""


def test_prod_refuses_a_clone_that_is_not_on_main(prod_workdir: Path, remote: Path, api: FakeApi) -> None:
    git(prod_workdir, "checkout", "-q", "-b", "side")
    assert run(prod_workdir, env="prod") == 1
    assert api.reads == [] and api.requests == [] and branches(remote) == ["main"]


def test_the_api_client_never_follows_a_redirect_with_the_token() -> None:
    request = urllib.request.Request("https://api.github.com/repos/acme/x/pulls", headers={"Authorization": "Bearer t"})
    handler = rr.NoRedirect()
    assert handler.redirect_request(request, io.BytesIO(), 307, "moved", {}, "https://evil.example/") is None
