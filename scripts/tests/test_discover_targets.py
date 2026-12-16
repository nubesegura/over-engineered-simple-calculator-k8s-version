"""Discovery of the alarm dimensions by tag, with faked answers of the AWS CLI (no AWS call)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import discover_targets as script
import pytest
from conftest import FakeCli, Reply

TAGGING = "resourcegroupstaggingapi get-resources"
ARN = "arn:aws:elasticloadbalancing:us-east-2:111122223333:"
REPO = "calculator-repo"
NAMESPACE = "calculator"


def load_balancer(name: str = "k8s-calc-abc", suffix: str = "0123456789abcdef") -> dict[str, Any]:
    return {"ResourceARN": f"{ARN}loadbalancer/app/{name}/{suffix}", "Tags": []}


def target_group(
    workload: str, ingress: str = "calculator-b-api", suffix: str | None = None, namespace: str = NAMESPACE
) -> dict[str, Any]:
    suffix = suffix or workload.encode().hex().ljust(16, "0")
    return {
        "ResourceARN": f"{ARN}targetgroup/k8s-calc-{workload}/{suffix}",
        "Tags": [{"Key": "ingress.k8s.aws/resource", "Value": f"{namespace}/{ingress}-{workload}:8443"}],
    }


def everything() -> dict[str, Any]:
    return {"ResourceTagMappingList": [load_balancer(), *(target_group(name) for name in script.WORKLOADS)]}


def test_dimensions_are_found_by_the_repository_tag(cli: FakeCli) -> None:
    cli.on(TAGGING, everything())
    values = script.discover(REPO, NAMESPACE)
    assert values["LoadBalancerDimension"] == "app/k8s-calc-abc/0123456789abcdef"
    assert values["TargetGroupHistory"].startswith("targetgroup/k8s-calc-history/")
    assert set(values) == {"LoadBalancerDimension", *(f"TargetGroup{name.capitalize()}" for name in script.WORKLOADS)}
    assert f"Key=repo-name,Values={REPO}" in cli.called(TAGGING)[0]


def test_no_node_group_is_looked_up_because_the_nodes_belong_to_the_platform(cli: FakeCli) -> None:
    cli.on(TAGGING, everything())
    script.discover(REPO, NAMESPACE)
    assert [call[1] for call in cli.calls] == ["resourcegroupstaggingapi"]


def test_the_preflight_target_groups_of_the_second_ingress_are_ignored(cli: FakeCli) -> None:
    resources = everything()
    resources["ResourceTagMappingList"] += [
        target_group(name, ingress="calculator-a-preflight", suffix=f"{i:016x}")
        for i, name in enumerate(script.WORKLOADS)
    ]
    cli.on(TAGGING, resources)
    values = script.discover(REPO, NAMESPACE)
    assert values["TargetGroupAdd"] == target_group("add")["ResourceARN"].split(":")[-1]


def test_the_namespace_of_the_contract_is_part_of_the_match(cli: FakeCli) -> None:
    cli.on(TAGGING, everything())
    with pytest.raises(script.DiscoveryError, match="0 target groups for the add service"):
        script.discover(REPO, "renamed")


def test_a_workload_is_matched_by_the_end_of_the_service_name_not_a_substring() -> None:
    assert script.owns_workload("calculator/calculator-b-api-add:8443", "add", "calculator")
    assert not script.owns_workload("calculator/calculator-b-api-address:8443", "add", "calculator")
    assert not script.owns_workload("", "add", "calculator")


def test_the_authenticated_ingress_name_is_the_one_of_the_chart() -> None:
    text = (Path(__file__).resolve().parents[2] / "chart" / "templates" / "ingress.yaml").read_text(encoding="utf-8")
    assert f"name: {script.API_INGRESS}" in text


def test_missing_load_balancer_says_the_application_may_not_be_synced(cli: FakeCli) -> None:
    cli.on(TAGGING, {"ResourceTagMappingList": []})
    with pytest.raises(script.DiscoveryError, match="no application load balancer.*Argo CD"):
        script.discover(REPO, NAMESPACE)


def test_two_load_balancers_are_refused_instead_of_guessing(cli: FakeCli) -> None:
    resources = everything()
    resources["ResourceTagMappingList"].append(load_balancer("k8s-other", "ffffffffffffffff"))
    cli.on(TAGGING, resources)
    with pytest.raises(script.DiscoveryError, match="2 application load balancers"):
        script.discover(REPO, NAMESPACE)


def test_a_missing_target_group_names_the_service(cli: FakeCli) -> None:
    listing = everything()
    listing["ResourceTagMappingList"] = [m for m in listing["ResourceTagMappingList"] if "-div" not in m["ResourceARN"]]
    cli.on(TAGGING, listing)
    with pytest.raises(script.DiscoveryError, match="0 target groups for the div service"):
        script.discover(REPO, NAMESPACE)


@pytest.mark.parametrize(("repo", "namespace"), [("", NAMESPACE), (REPO, ""), ("bad name;", NAMESPACE), (REPO, "a b")])
def test_empty_or_odd_names_are_refused_before_any_call(cli: FakeCli, repo: str, namespace: str) -> None:
    with pytest.raises(script.DiscoveryError, match="unexpected format"):
        script.discover(repo, namespace)
    assert not cli.calls


def test_an_unexpected_arn_is_reported_without_the_account() -> None:
    with pytest.raises(script.DiscoveryError, match="unexpected ARN for a targetgroup"):
        script.dimension(f"{ARN}other/x/y", "targetgroup")


def test_main_exits_1_with_an_error_annotation_when_something_is_absent(
    cli: FakeCli, capsys: pytest.CaptureFixture[str]
) -> None:
    cli.on(TAGGING, {"ResourceTagMappingList": []})
    assert script.main(["--repo-name", REPO, "--namespace", NAMESPACE]) == 1
    assert capsys.readouterr().out.startswith("::error::no application load balancer")


def test_main_writes_cfn_param_lines(cli: FakeCli, tmp_path: Path) -> None:
    cli.on(TAGGING, everything())
    github_env = tmp_path / "env"
    github_env.write_text("EXISTING=1\n", encoding="utf-8")
    assert script.main(["--repo-name", REPO, "--namespace", NAMESPACE, "--github-env", str(github_env)]) == 0
    lines = github_env.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "EXISTING=1" and "CFN_PARAM_LoadBalancerDimension=app/k8s-calc-abc/0123456789abcdef" in lines
    assert len([line for line in lines if line.startswith("CFN_PARAM_TargetGroup")]) == 5


def test_a_failing_aws_call_is_reported_without_a_traceback(cli: FakeCli, capsys: pytest.CaptureFixture[str]) -> None:
    cli.on(TAGGING, Reply(returncode=255, stderr="AccessDenied: not allowed"))
    assert script.main(["--repo-name", REPO, "--namespace", NAMESPACE]) == 1
    assert "resourcegroupstaggingapi get-resources failed: AccessDenied" in capsys.readouterr().out


# --------------------------------------------------------------------------- review fixes: late target groups
def test_target_groups_that_appear_late_are_found_by_the_retry(cli: FakeCli) -> None:
    early = {"ResourceTagMappingList": [load_balancer()]}
    cli.on(TAGGING, [early, early, everything()])
    values = script.discover(REPO, NAMESPACE, wait_seconds=60, poll_seconds=15)
    assert "TargetGroupAdd" in values
    assert len(cli.called(TAGGING)) == 3


def test_the_retry_is_bounded_and_the_error_says_how_long_it_waited(cli: FakeCli) -> None:
    cli.on(TAGGING, {"ResourceTagMappingList": [load_balancer()]})
    with pytest.raises(script.DiscoveryError, match=r"0 target groups for the add service.*after 60 seconds"):
        script.discover(REPO, NAMESPACE, wait_seconds=60, poll_seconds=15)
    assert len(cli.called(TAGGING)) == 5  # one first read and four polls


def test_an_ambiguous_answer_is_not_retried(cli: FakeCli) -> None:
    resources = everything()
    resources["ResourceTagMappingList"].append(load_balancer("k8s-other", "ffffffffffffffff"))
    cli.on(TAGGING, resources)
    with pytest.raises(script.DiscoveryError, match="2 application load balancers"):
        script.discover(REPO, NAMESPACE, wait_seconds=60, poll_seconds=15)
    assert len(cli.called(TAGGING)) == 1


def test_a_failing_aws_call_is_not_retried(cli: FakeCli) -> None:
    cli.on(TAGGING, Reply(returncode=255, stderr="AccessDenied"))
    with pytest.raises(script.DiscoveryError, match="AccessDenied"):
        script.discover(REPO, NAMESPACE, wait_seconds=60, poll_seconds=15)
    assert len(cli.called(TAGGING)) == 1


def test_main_waits_five_minutes_by_default_and_the_wait_is_configurable(cli: FakeCli) -> None:
    cli.on(TAGGING, {"ResourceTagMappingList": []})
    assert script.main(["--repo-name", REPO, "--namespace", NAMESPACE]) == 1
    assert len(cli.called(TAGGING)) == 300 // 15 + 1
    cli.calls.clear()
    assert script.main(["--repo-name", REPO, "--namespace", NAMESPACE, "--wait-seconds", "0"]) == 1
    assert len(cli.called(TAGGING)) == 1


def test_a_hanging_aws_call_is_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    def hang(command: list[str], **kwargs: Any) -> None:
        assert kwargs["timeout"] > 0
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", hang)
    with pytest.raises(script.DiscoveryError, match="timed out"):
        script.discover(REPO, NAMESPACE)


def test_a_value_with_a_control_character_is_never_written_to_the_environment_file(
    cli: FakeCli, tmp_path: Path
) -> None:
    resources = everything()
    resources["ResourceTagMappingList"][0] = load_balancer("k8s-calc\nINJECTED=1")
    cli.on(TAGGING, resources)
    github_env = tmp_path / "env"
    assert script.main(["--repo-name", REPO, "--namespace", NAMESPACE, "--github-env", str(github_env)]) == 1
    assert not github_env.exists()
