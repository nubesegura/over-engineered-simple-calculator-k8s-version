"""Deployment preflight for the platform contract (task M4.2, requirements 4.2 and 4.3): fake SSM reader, no AWS."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import boto3
import pytest
import yaml
from botocore.stub import Stubber
from calc_cfn import load_parameters
from contract_check import (
    CONTRACT_OWNERS,
    EXIT_ACCESS,
    EXIT_OK,
    EXIT_REFUSED,
    EXIT_USAGE,
    PLATFORM_REPOSITORY,
    PreflightError,
    PreflightPass,
    change_set_input_problems,
    change_set_problems,
    contract_parameter_names,
    main,
    missing_parameter_message,
    network_problems,
    read_parameter_file_tier,
    require_preflight,
    require_safe_change_set,
    ssm_reader,
    version_message,
)

SECRET_VALUE = "vpc-0123456789abcdef0"
CONTRACT_PARAMETERS = frozenset({"VpcId", "PrivateSubnetIds"})


REPO_ROOT = Path(__file__).resolve().parents[2]


def chart_network(env: str) -> dict[str, Any]:
    """The `network` block of chart/values-<env>.yaml, read directly (not through the code under test)."""
    values = yaml.safe_load((REPO_ROOT / "chart" / f"values-{env}.yaml").read_text(encoding="utf-8"))
    network: dict[str, Any] = values["network"]
    return network


def platform(env: str = "dev", **overrides: str | None) -> dict[str, str]:
    values = {f"/platform/{env}/{name}": SECRET_VALUE for name in CONTRACT_OWNERS}
    network = chart_network(env)
    values[f"/platform/{env}/network/vpc-cidr"] = network["vpcCidr"]
    values[f"/platform/{env}/network/public-subnet-cidrs"] = ",".join(network["albCidrs"])
    values[f"/platform/{env}/contract-version"] = "1.1.0"
    values[f"/platform/{env}/env-type"] = env
    for name, value in overrides.items():
        key = f"/platform/{env}/{name.replace('__', '/').replace('_', '-')}"
        if value is None:
            values.pop(key)
        else:
            values[key] = value
    return values


def described(*changes: dict[str, Any], **extra: Any) -> dict[str, Any]:
    """A complete describe-change-set result."""
    return {"Status": "CREATE_COMPLETE", "Changes": list(changes), **extra}


def reader(values: dict[str, str]) -> Any:
    return values.get


def test_all_parameters_present_passes() -> None:
    proof = require_preflight(reader(platform()), "dev", "dev", "dev")
    assert proof == PreflightPass(env="dev", contract_version="1.1.0")


def test_missing_parameter_stops_with_the_message_naming_parameter_and_stack() -> None:
    values = platform(network__private_subnet_ids=None)
    with pytest.raises(PreflightError) as failure:
        require_preflight(reader(values), "dev", "dev", "dev")
    assert failure.value.problems == [missing_parameter_message("dev", "network/private-subnet-ids")]
    message = failure.value.problems[0]
    assert "/platform/dev/network/private-subnet-ids" in message
    assert "stk-useast2-platform-network-dev" in message
    assert PLATFORM_REPOSITORY in message
    assert SECRET_VALUE not in message


def test_missing_application_namespace_names_the_platform_apps_stack() -> None:
    values = platform(apps__calculator__namespace=None)
    with pytest.raises(PreflightError) as failure:
        require_preflight(reader(values), "dev", "dev", "dev")
    assert failure.value.problems == [missing_parameter_message("dev", "apps/calculator/namespace")]
    message = failure.value.problems[0]
    assert "/platform/dev/apps/calculator/namespace" in message
    assert "stk-useast2-platform-apps-dev" in message
    assert PLATFORM_REPOSITORY in message


def test_every_missing_parameter_is_reported() -> None:
    with pytest.raises(PreflightError) as failure:
        require_preflight(reader({}), "prod", "prod", "prod")
    assert len(failure.value.problems) == len(CONTRACT_OWNERS)
    assert "stk-useast2-platform-cluster-prod" in " ".join(failure.value.problems)


@pytest.mark.parametrize("published", ["2.0.0", "1.0.0", "1.0.9", "latest", ""])
def test_contract_version_mismatch_fails(published: str) -> None:
    with pytest.raises(PreflightError) as failure:
        require_preflight(reader(platform(contract_version=published)), "dev", "dev", "dev")
    assert "contract version" in failure.value.problems[0]


@pytest.mark.parametrize("published", ["1.1.0", "1.1.4", "1.2.0", "1.1.0\n"])
def test_compatible_contract_versions_pass(published: str) -> None:
    assert version_message(published) is None


@pytest.mark.parametrize(
    ("github", "file_tier", "platform_tier"),
    [("prod", "dev", "dev"), ("dev", "prod", "dev"), ("dev", "dev", "prod")],
)
def test_tier_mismatch_fails_without_values(github: str, file_tier: str, platform_tier: str) -> None:
    values = platform(env_type=platform_tier)
    with pytest.raises(PreflightError) as failure:
        require_preflight(reader(values), "dev", github, file_tier)
    assert len(failure.value.problems) == 1
    assert "tier mismatch" in failure.value.problems[0]
    assert SECRET_VALUE not in failure.value.problems[0]


def test_the_patch_number_does_not_matter_for_compatibility() -> None:
    assert version_message("1.2.0", "1.1.5") is None
    assert version_message("1.1.0", "1.1.5") is None
    assert version_message("1.0.9", "1.1.5") is not None


def test_preflight_reads_each_parameter_once() -> None:
    calls: list[str] = []

    def read(name: str) -> str | None:
        calls.append(name)
        return platform().get(name)

    require_preflight(read, "dev", "dev", "dev")
    assert len(calls) == len(set(calls)) == len(CONTRACT_OWNERS)


def test_unknown_environment_is_refused() -> None:
    with pytest.raises(PreflightError):
        require_preflight(reader({}), "staging", "staging", "staging")


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_parameter_files_match_the_tier_and_the_contract(env: str) -> None:
    assert read_parameter_file_tier(env) == env
    names = contract_parameter_names(load_parameters(env)["Parameters"])
    # contract pin: the template parameters fed by /platform/ (docs/platform-contract.md, "Consumed by" column)
    assert names == {
        "VpcId",
        "PrivateSubnetIds",
        "NodeSecurityGroupId",
        "ClusterName",
        "PlatformNodeRoleName",
        "Namespace",
    }


def change(
    logical_id: str = "Group",
    action: str = "Modify",
    replacement: str = "False",
    causes: tuple[tuple[str, str], ...] = (),
) -> dict[str, Any]:
    return {
        "Type": "Resource",
        "ResourceChange": {
            "Action": action,
            "LogicalResourceId": logical_id,
            "ResourceType": "AWS::EC2::SecurityGroup",
            "Replacement": replacement,
            "Details": [{"ChangeSource": source, "CausingEntity": entity} for source, entity in causes],
        },
    }


def test_change_set_with_only_own_changes_is_safe() -> None:
    own = change(causes=(("ParameterReference", "LogicalIdOfOwnParameter"), ("DirectModification", "VpcId")))
    require_safe_change_set(described(own, change("New", action="Add")), CONTRACT_PARAMETERS)


def test_change_set_without_changes_has_no_problems() -> None:
    assert change_set_problems({}, CONTRACT_PARAMETERS) == []


def test_removal_caused_by_a_non_contract_entity_still_stops() -> None:
    removed = change("Old", action="Remove", causes=(("ParameterReference", "OwnParameter"),))
    assert change_set_problems({"Changes": [removed]}, CONTRACT_PARAMETERS) == [
        "Change set removes Old (AWS::EC2::SecurityGroup)."
    ]


def test_details_without_a_causing_entity_and_dynamic_actions_are_tolerated() -> None:
    odd = change("Odd", action="Dynamic")
    odd["ResourceChange"]["Details"] = [{"ChangeSource": "ParameterReference"}]
    assert change_set_problems({"Changes": [odd]}, CONTRACT_PARAMETERS) == []


@pytest.mark.parametrize(
    ("data", "fragment"),
    [
        ({"Status": "CREATE_COMPLETE", "NextToken": "abc", "Changes": []}, "NextToken"),
        ({"Status": "FAILED", "Changes": []}, "FAILED"),
        ({"Changes": []}, "Status"),
    ],
)
def test_incomplete_change_set_input_is_refused(data: dict[str, Any], fragment: str) -> None:
    problems = change_set_input_problems(data)
    assert len(problems) == 1 and fragment in problems[0]
    with pytest.raises(PreflightError):
        require_safe_change_set(data, CONTRACT_PARAMETERS)


def test_complete_change_set_input_has_no_input_problems() -> None:
    assert change_set_input_problems(described()) == []


@pytest.mark.parametrize("replacement", ["True", "Conditional"])
def test_replacement_stops(replacement: str) -> None:
    problems = change_set_problems({"Changes": [change("Db", replacement=replacement)]}, CONTRACT_PARAMETERS)
    assert problems == [f"Change set replaces Db (AWS::EC2::SecurityGroup) (Replacement {replacement})."]


def test_removal_stops() -> None:
    assert "removes Old" in change_set_problems({"Changes": [change("Old", action="Remove")]}, CONTRACT_PARAMETERS)[0]


def test_change_caused_by_a_contract_value_stops_without_printing_values() -> None:
    changed = change("Sg", causes=(("ParameterReference", "VpcId"),))
    with pytest.raises(PreflightError) as failure:
        require_safe_change_set(described(changed), CONTRACT_PARAMETERS)
    assert len(failure.value.problems) == 1
    assert "VpcId" in failure.value.problems[0]
    assert "Sg" in failure.value.problems[0]


def test_replacement_by_contract_value_reports_both_reasons() -> None:
    changed = change("Sg", replacement="True", causes=(("ParameterReference", "PrivateSubnetIds"),))
    assert len(change_set_problems({"Changes": [changed]}, CONTRACT_PARAMETERS)) == 2


def test_cli_preflight_exit_codes(capsys: pytest.CaptureFixture[str]) -> None:
    args = ["preflight", "--env", "dev", "--github-environment", "dev"]
    assert main(args, reader(platform())) == EXIT_OK
    assert main(args, reader(platform(cluster__name=None))) == EXIT_REFUSED
    err = capsys.readouterr().err
    assert "/platform/dev/cluster/name" in err
    assert SECRET_VALUE not in err


def test_cli_access_error_prints_only_the_code(capsys: pytest.CaptureFixture[str]) -> None:
    class DeniedError(Exception):
        response = {"Error": {"Code": "AccessDeniedException", "Message": SECRET_VALUE}}

    def deny(_name: str) -> str | None:
        raise DeniedError

    code = main(["preflight", "--env", "dev", "--github-environment", "dev"], deny)
    err = capsys.readouterr().err
    assert code == EXIT_ACCESS
    assert "AccessDeniedException" in err
    assert SECRET_VALUE not in err


def test_cli_change_set_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    safe = tmp_path / "safe.json"
    safe.write_text(json.dumps(described(change(action="Add"))), encoding="utf-8")
    unsafe = tmp_path / "unsafe.json"
    unsafe.write_text(json.dumps(described(change("Sg", causes=(("ParameterReference", "VpcId"),)))), encoding="utf-8")
    assert main(["change-set", "--env", "dev", "--file", str(safe)]) == EXIT_OK
    assert main(["change-set", "--env", "dev", "--file", str(unsafe)]) == EXIT_REFUSED
    assert "VpcId" in capsys.readouterr().err
    assert main(["change-set", "--env", "dev", "--file", str(tmp_path / "missing.json")]) == EXIT_USAGE


@pytest.mark.parametrize("content", ["not json", "[]", '"text"', "42", "null"])
def test_cli_change_set_with_a_bad_shape_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str
) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text(content, encoding="utf-8")
    assert main(["change-set", "--env", "dev", "--file", str(bad)]) == EXIT_USAGE
    assert "cannot read the input" in capsys.readouterr().err


def test_cli_change_set_refuses_a_truncated_or_failed_input(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    paged = tmp_path / "paged.json"
    paged.write_text(json.dumps(described(NextToken="abc")), encoding="utf-8")
    assert main(["change-set", "--env", "dev", "--file", str(paged)]) == EXIT_REFUSED
    assert "NextToken" in capsys.readouterr().err


def test_cli_change_set_reads_standard_input(monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(described(change(action="Add")))))
    assert main(["change-set", "--env", "dev", "--file", "-"]) == EXIT_OK
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(described(change(action="Remove")))))
    assert main(["change-set", "--env", "dev", "--file", "-"]) == EXIT_REFUSED


def ssm_stub() -> tuple[Any, Stubber]:
    client = boto3.client(
        "ssm",
        region_name="us-east-2",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",  # noqa: S106
    )
    return client, Stubber(client)


def test_ssm_reader_returns_the_value_and_none_for_a_missing_parameter() -> None:
    client, stub = ssm_stub()
    stub.add_response("get_parameter", {"Parameter": {"Value": "1.1.0"}}, {"Name": "/platform/dev/contract-version"})
    stub.add_client_error("get_parameter", service_error_code="ParameterNotFound", expected_params={"Name": "/p/x"})
    with stub:
        read = ssm_reader(client)
        assert read("/platform/dev/contract-version") == "1.1.0"
        assert read("/p/x") is None
    stub.assert_no_pending_responses()


def test_ssm_reader_propagates_other_errors() -> None:
    client, stub = ssm_stub()
    stub.add_client_error("get_parameter", service_error_code="AccessDeniedException")
    with stub, pytest.raises(client.exceptions.ClientError) as failure:
        ssm_reader(client)("/platform/dev/env-type")
    assert failure.value.response["Error"]["Code"] == "AccessDeniedException"


@pytest.mark.parametrize(
    "name",
    ["ingress-class", "alb-frontend-security-group-id", "alb-backend-security-group-id"],
)
def test_a_missing_ingress_value_of_the_application_names_the_platform_apps_stack(name: str) -> None:
    """The deploy script publishes these to the chart: a missing one is reported by name, not at the helm render."""
    values = platform("dev")
    del values[f"/platform/dev/apps/calculator/{name}"]
    with pytest.raises(PreflightError) as failure:
        require_preflight(values.get, "dev", "dev", "dev")
    assert failure.value.problems == [missing_parameter_message("dev", f"apps/calculator/{name}")]
    assert "stk-useast2-platform-apps-dev" in failure.value.problems[0]


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_the_chart_network_values_match_the_platform_contract(env: str) -> None:
    proof = require_preflight(reader(platform(env)), env, env, env)
    assert proof.env == env


def test_the_contract_publishes_the_vpc_and_the_public_subnet_ranges() -> None:
    assert CONTRACT_OWNERS["network/vpc-cidr"] == "network"
    assert CONTRACT_OWNERS["network/public-subnet-cidrs"] == "network"


def test_a_vpc_range_that_differs_from_the_chart_stops_without_printing_values() -> None:
    values = platform(network__vpc_cidr="10.99.0.0/16")
    with pytest.raises(PreflightError) as failure:
        require_preflight(reader(values), "dev", "dev", "dev")
    message = failure.value.problems[0]
    assert "network.vpcCidr" in message and "/platform/dev/network/vpc-cidr" in message
    assert "chart/values-dev.yaml" in message
    assert all("10.99.0.0" not in problem and "10.30.0.0" not in problem for problem in failure.value.problems)


def test_a_public_subnet_range_that_differs_from_the_chart_stops() -> None:
    values = platform(network__public_subnet_cidrs="10.30.1.0/24,10.30.9.0/24")
    with pytest.raises(PreflightError) as failure:
        require_preflight(reader(values), "dev", "dev", "dev")
    [message] = failure.value.problems
    assert "network.albCidrs" in message and "/platform/dev/network/public-subnet-cidrs" in message
    assert "10.30.9.0" not in message


def test_the_order_of_the_public_subnet_ranges_does_not_matter() -> None:
    first, second = chart_network("dev")["albCidrs"]
    assert not network_problems(reader(platform(network__public_subnet_cidrs=f"{second}, {first}")), "dev")


def test_the_database_ranges_must_sit_inside_the_published_vpc_range() -> None:
    chart = {**chart_network("dev"), "databaseCidrs": ["10.40.11.0/24", "10.30.12.0/24"]}
    [message] = network_problems(reader(platform()), "dev", chart)
    assert "network.databaseCidrs" in message and "/platform/dev/network/vpc-cidr" in message
    assert "10.40.11.0" not in message


def test_the_database_ranges_must_not_overlap_the_load_balancer_ranges() -> None:
    chart = {**chart_network("dev"), "databaseCidrs": ["10.30.1.0/24", "10.30.12.0/24"]}
    [message] = network_problems(reader(platform()), "dev", chart)
    assert "network.databaseCidrs" in message and "network.albCidrs" in message


@pytest.mark.parametrize("bad", ["not-a-cidr", "", "10.30.0.0/16,oops"])
def test_a_published_value_that_is_not_a_cidr_is_a_problem_not_a_crash(bad: str) -> None:
    problems = network_problems(reader(platform(network__vpc_cidr=bad, network__public_subnet_cidrs=bad)), "dev")
    assert len(problems) >= 2
    assert all("not a valid CIDR" in problem or "differs" in problem for problem in problems)


def test_a_chart_value_that_is_missing_or_malformed_is_a_problem() -> None:
    problems = network_problems(reader(platform()), "dev", {"vpcCidr": 7, "albCidrs": "x"})
    assert any("network.vpcCidr" in problem for problem in problems)
    assert any("network.albCidrs" in problem for problem in problems)
    assert any("network.databaseCidrs" in problem for problem in problems)


def test_an_unreadable_chart_values_file_is_reported_by_type_only(tmp_path: Path) -> None:
    problems = network_problems(reader(platform()), "dev", directory=tmp_path)
    assert problems == ["Cannot read the network values of chart/values-dev.yaml (FileNotFoundError)."]


def test_a_missing_network_parameter_is_reported_once_by_the_contract_check_only() -> None:
    values = platform(network__vpc_cidr=None)
    with pytest.raises(PreflightError) as failure:
        require_preflight(reader(values), "dev", "dev", "dev")
    assert failure.value.problems == [missing_parameter_message("dev", "network/vpc-cidr")]


def test_the_cli_refuses_a_cidr_mismatch(capsys: pytest.CaptureFixture[str]) -> None:
    args = ["preflight", "--env", "prod", "--github-environment", "prod"]
    assert main(args, reader(platform("prod", network__vpc_cidr="10.1.0.0/16"))) == EXIT_REFUSED
    assert "network.vpcCidr" in capsys.readouterr().err
