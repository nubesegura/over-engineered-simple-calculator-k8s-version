"""Tests of scripts/iac_owner_guard.py with faked AWS CLI responses (no AWS access).

check: owner none, terraform or cloudformation, each with the requested tool (six cases), both tools, and
unreadable CloudFormation or Terraform state. detect: none, terraform, cloudformation, both, unreadable.
Terraform is a path of dev only: the cases use a fixture stacks file, and the real stacks.json is checked to look
for a state in dev and never in prod.
"""

from __future__ import annotations

import json
from pathlib import Path

import iac_owner_guard as guard
import pytest
from conftest import REPO

STATE_BUCKET = "state-mock"
STACK_SECURITY = "stk-useast2-oecalc-eks-security-dev"
STATE_WITH_RESOURCES = json.dumps(
    {
        "version": 4,
        "resources": [
            {"mode": "data", "type": "aws_region", "instances": [{}]},
            {
                "mode": "managed",
                "type": "aws_vpc",
                "instances": [{"attributes": {"secret": "never printed"}}],
            },
        ],
    }
)
STATE_EMPTY = json.dumps({"version": 4, "resources": []})


@pytest.fixture
def stacks_file(tmp_path: Path) -> Path:
    entries = [
        {"unit": unit, "stack": f"stk-useast2-oecalc-eks-{unit}-dev"} for unit in ("security", "network", "alarms")
    ]
    data = {
        "region": "us-east-2",
        "repository": "repo",
        "terraformState": {
            "dev": {"bucketParameter": "/mock/bucket", "keyPattern": "{repository}/{env}/{unit}/terraform.tfstate"}
        },
        "environments": {"dev": entries},
        "keptStacks": {"dev": [{"unit": "history", "stack": "stk-history"}]},
    }
    path = tmp_path / "stacks.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


class FakeAws:
    """Answers the CLI calls of the guard from a small in-memory description of the account."""

    def __init__(
        self,
        stacks: dict[str, str] | None = None,
        states: dict[str, str] | None = None,
        cfn_error: bool = False,
        s3_error: bool = False,
    ) -> None:
        self.stacks = stacks or {}
        self.states = states or {}
        self.cfn_error = cfn_error
        self.s3_error = s3_error
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], region: str, profile: str | None) -> guard.CliResult:
        self.calls.append(args)
        if args[:2] == ["ssm", "get-parameter"]:
            return guard.CliResult(0, STATE_BUCKET + "\n", "")
        if args[:2] == ["cloudformation", "describe-stacks"]:
            if self.cfn_error:
                return guard.CliResult(254, "", "An error occurred (AccessDenied) when calling DescribeStacks")
            name = args[args.index("--stack-name") + 1]
            if name not in self.stacks:
                return guard.CliResult(
                    254, "", f"An error occurred (ValidationError): Stack with id {name} does not exist"
                )
            return guard.CliResult(0, json.dumps({"Stacks": [{"StackStatus": self.stacks[name]}]}), "")
        if args[:2] == ["s3api", "head-object"]:
            if self.s3_error:
                return guard.CliResult(
                    254, "", "An error occurred (403) when calling the HeadObject operation: Forbidden"
                )
            unit = args[args.index("--key") + 1].split("/")[-2]
            if unit not in self.states:
                return guard.CliResult(
                    254, "", "An error occurred (404) when calling the HeadObject operation: Not Found"
                )
            return guard.CliResult(0, "{}", "")
        if args[:2] == ["s3api", "get-object"]:
            unit = args[args.index("--key") + 1].split("/")[-2]
            if unit == "alarms" and "broken-get" in self.states:
                return guard.CliResult(1, "", "boom")
            Path(args[args.index("--key") + 2]).write_text(self.states[unit], encoding="utf-8")
            return guard.CliResult(0, "{}", "")
        raise AssertionError(f"unexpected AWS CLI call: {args}")


def run_guard(
    monkeypatch: pytest.MonkeyPatch,
    fake: FakeAws,
    stacks_file: Path,
    tool: str,
    capsys: pytest.CaptureFixture[str],
) -> tuple[int, str]:
    monkeypatch.setattr(guard, "run_aws", fake)
    code = guard.main(["check", "--tool", tool, "--env", "dev", "--stacks-file", str(stacks_file)])
    return code, capsys.readouterr().out


def run_detect(
    monkeypatch: pytest.MonkeyPatch, fake: FakeAws, stacks_file: Path, capsys: pytest.CaptureFixture[str]
) -> tuple[int, str]:
    monkeypatch.setattr(guard, "run_aws", fake)
    code = guard.main(["detect", "--env", "dev", "--stacks-file", str(stacks_file)])
    return code, capsys.readouterr().out


def cfn_owned() -> FakeAws:
    return FakeAws(stacks={STACK_SECURITY: "ROLLBACK_COMPLETE"})


def tf_owned() -> FakeAws:
    return FakeAws(states={"network": STATE_WITH_RESOURCES, "security": STATE_EMPTY})


@pytest.mark.parametrize(
    ("fake", "tool", "code"),
    [
        (FakeAws(states={"security": STATE_EMPTY}), "terraform", guard.EXIT_ALLOWED),
        (FakeAws(), "cloudformation", guard.EXIT_ALLOWED),
        (tf_owned(), "terraform", guard.EXIT_ALLOWED),
        (tf_owned(), "cloudformation", guard.EXIT_OTHER_TOOL),
        (cfn_owned(), "cloudformation", guard.EXIT_ALLOWED),
        (cfn_owned(), "terraform", guard.EXIT_OTHER_TOOL),
        (
            FakeAws(
                stacks={"stk-useast2-oecalc-eks-network-dev": "UPDATE_IN_PROGRESS"},
                states={"alarms": STATE_WITH_RESOURCES},
            ),
            "terraform",
            guard.EXIT_BOTH_TOOLS,
        ),
        (FakeAws(cfn_error=True), "cloudformation", guard.EXIT_UNREADABLE),
        (FakeAws(s3_error=True), "terraform", guard.EXIT_UNREADABLE),
    ],
)
def test_check_nine_cases(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stacks_file: Path,
    fake: FakeAws,
    tool: str,
    code: int,
) -> None:
    result, out = run_guard(monkeypatch, fake, stacks_file, tool, capsys)
    assert result == code
    assert "never printed" not in out


@pytest.mark.parametrize(
    ("fake", "tool", "store", "code"),
    [
        (FakeAws(stacks={"stk-history": "CREATE_COMPLETE"}), "terraform", "dynamodb", guard.EXIT_OTHER_TOOL),
        (FakeAws(stacks={"stk-history": "CREATE_COMPLETE"}), "terraform", "postgres", guard.EXIT_ALLOWED),
        (FakeAws(states={"history": STATE_WITH_RESOURCES}), "cloudformation", "dynamodb", guard.EXIT_OTHER_TOOL),
        # history alone never makes Terraform the owner of dev
        (FakeAws(states={"history": STATE_WITH_RESOURCES}), "cloudformation", "postgres", guard.EXIT_ALLOWED),
        (FakeAws(states={"history": STATE_WITH_RESOURCES}), "terraform", "dynamodb", guard.EXIT_ALLOWED),
    ],
)
def test_the_history_table_belongs_to_one_tool(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stacks_file: Path,
    fake: FakeAws,
    tool: str,
    store: str,
    code: int,
) -> None:
    monkeypatch.setenv("DATA_STORE", store)
    assert run_guard(monkeypatch, fake, stacks_file, tool, capsys)[0] == code


def test_check_reports_the_owner_and_never_the_state_content(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stacks_file: Path
) -> None:
    _, out = run_guard(monkeypatch, tf_owned(), stacks_file, "cloudformation", capsys)
    assert "network: 1 resources" in out
    assert "deployed with terraform" in out
    assert "Destroy it with that tool" in out
    _, out = run_guard(monkeypatch, cfn_owned(), stacks_file, "terraform", capsys)
    assert f"{STACK_SECURITY} (ROLLBACK_COMPLETE)" in out
    assert "deployed with cloudformation" in out


def test_check_unreadable_says_failing_closed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stacks_file: Path
) -> None:
    _, out = run_guard(monkeypatch, FakeAws(cfn_error=True), stacks_file, "cloudformation", capsys)
    assert "Failing closed" in out


@pytest.mark.parametrize(
    ("fake", "expected"),
    [
        (FakeAws(states={"security": STATE_EMPTY}), (0, "owner=none\n")),
        (tf_owned(), (0, "owner=terraform\n")),
        (cfn_owned(), (0, "owner=cloudformation\n")),
        (
            FakeAws(
                stacks={"stk-useast2-oecalc-eks-alarms-dev": "DELETE_FAILED"},
                states={"alarms": STATE_WITH_RESOURCES},
            ),
            (guard.EXIT_BOTH_TOOLS, "owner=both\n"),
        ),
        (FakeAws(s3_error=True), (guard.EXIT_UNREADABLE, "")),
        (FakeAws(cfn_error=True), (guard.EXIT_UNREADABLE, "")),
    ],
)
def test_detect_five_outputs(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stacks_file: Path,
    fake: FakeAws,
    expected: tuple[int, str],
) -> None:
    assert run_detect(monkeypatch, fake, stacks_file, capsys) == expected


def test_a_delete_complete_stack_is_not_an_owner(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stacks_file: Path
) -> None:
    fake = FakeAws(stacks={STACK_SECURITY: "DELETE_COMPLETE"})
    assert run_detect(monkeypatch, fake, stacks_file, capsys) == (0, "owner=none\n")


def test_real_stacks_file_looks_for_a_terraform_state_in_dev_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = REPO / "aws" / "templates" / "stacks.json"
    fake = FakeAws(states={"security": STATE_WITH_RESOURCES})
    assert run_detect(monkeypatch, fake, real, capsys) == (0, "owner=terraform\n")
    assert fake.calls[9][:4] == ["ssm", "get-parameter", "--name", "/addons/org/tfstate/bucket-name"]
    keys = [c[c.index("--key") + 1] for c in fake.calls if c[:2] == ["s3api", "head-object"]]
    assert keys[0] == "over-engineered-simple-calculator-k8s-version/dev/security/terraform.tfstate" and len(keys) == 9
    prod = FakeAws()
    monkeypatch.setattr(guard, "run_aws", prod)
    assert guard.main(["check", "--tool", "cloudformation", "--env", "prod", "--stacks-file", str(real)]) == 0
    assert {tuple(c[:2]) for c in prod.calls} == {("cloudformation", "describe-stacks")}


def test_malformed_state_fails_closed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stacks_file: Path
) -> None:
    code, _ = run_guard(monkeypatch, FakeAws(states={"network": "not json"}), stacks_file, "terraform", capsys)
    assert code == guard.EXIT_UNREADABLE


def test_state_download_failure_fails_closed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stacks_file: Path
) -> None:
    fake = FakeAws(states={"alarms": STATE_EMPTY, "broken-get": ""})
    code, _ = run_guard(monkeypatch, fake, stacks_file, "terraform", capsys)
    assert code == guard.EXIT_UNREADABLE


def test_malformed_stack_response_fails_closed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stacks_file: Path
) -> None:
    fake = FakeAws(stacks={"stk-useast2-oecalc-eks-network-dev": "x"})
    original = fake.__call__

    def broken(args: list[str], region: str, profile: str | None) -> guard.CliResult:
        if args[:2] == ["cloudformation", "describe-stacks"]:
            return guard.CliResult(0, "<html>", "")
        return original(args, region, profile)

    monkeypatch.setattr(guard, "run_aws", broken)
    assert (
        guard.main(["check", "--tool", "terraform", "--env", "dev", "--stacks-file", str(stacks_file)])
        == guard.EXIT_UNREADABLE
    )


def test_stack_without_a_status_fails_closed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stacks_file: Path
) -> None:
    monkeypatch.setattr(guard, "run_aws", lambda *_a: guard.CliResult(0, json.dumps({"Stacks": [{}]}), ""))
    assert (
        guard.main(["check", "--tool", "terraform", "--env", "dev", "--stacks-file", str(stacks_file)])
        == guard.EXIT_UNREADABLE
    )


@pytest.mark.parametrize("reply", [(255, "", "AccessDenied"), (0, "None\n", ""), (0, "", "")])
def test_an_unreadable_state_bucket_name_fails_closed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stacks_file: Path, reply: tuple[int, str, str]
) -> None:
    fake = FakeAws()

    def answer(args: list[str], region: str, profile: str | None) -> guard.CliResult:
        return guard.CliResult(*reply) if args[0] == "ssm" else fake(args, region, profile)

    monkeypatch.setattr(guard, "run_aws", answer)
    assert guard.main(["check", "--tool", "terraform", "--env", "dev", "--stacks-file", str(stacks_file)]) == 4


def test_missing_stacks_file_fails_closed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = guard.main(["detect", "--env", "dev", "--stacks-file", str(tmp_path / "missing.json")])
    assert code == guard.EXIT_UNREADABLE


def test_invalid_arguments_fail_closed() -> None:
    with pytest.raises(SystemExit) as raised:
        guard.main(["check", "--tool", "pulumi", "--env", "dev"])
    assert raised.value.code == guard.EXIT_UNREADABLE


def test_prod_message_mentions_no_switch() -> None:
    code, message = guard.decide("cloudformation", "prod", False, True)
    assert code == guard.EXIT_OTHER_TOOL
    assert "not supported" in message


def test_run_aws_returns_cli_errors_as_results(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*_a: object, **_k: object) -> None:
        raise OSError("no aws")

    monkeypatch.setattr("subprocess.run", missing)
    result = guard.run_aws(["sts", "get-caller-identity"], "us-east-2", "profile")
    assert result.returncode == 255
    assert "no aws" in result.stderr


def test_the_kept_history_stack_alone_gives_no_owner(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeAws(stacks={"stk-useast2-oecalc-eks-history-dev": "UPDATE_COMPLETE"})
    assert run_detect(monkeypatch, fake, REPO / "aws" / "templates" / "stacks.json", capsys) == (0, "owner=none\n")
