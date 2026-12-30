"""Tests of scripts/post_destroy_check.py with a faked AWS CLI (read-only calls only)."""

from __future__ import annotations

import argparse
from typing import Any

import post_destroy_check as check
import pytest
from conftest import FakeCli, Reply

REPO_NAME = "over-engineered-simple-calculator-k8s-version"
ACCT = "123456789012"
NAT_ARN = f"arn:aws:ec2:us-east-2:{ACCT}:natgateway/nat-1"
ALB_ARN = f"arn:aws:elasticloadbalancing:us-east-2:{ACCT}:loadbalancer/app/k8s-x/abc"
KEY_ARN = f"arn:aws:kms:us-east-2:{ACCT}:key/1111"
TOPIC_ARN = f"arn:aws:sns:us-east-2:{ACCT}:sns-useast2-oecalc-eks-alerts-dev"


class Account:
    """What the faked account holds; each field is the answer of one read-only call."""

    def __init__(self) -> None:
        self.tagged: list[str] = []
        self.elb_only: list[str] = []  # load balancers and target groups: tagged repo-name only (no env-type)
        self.queries: list[list[str]] = []
        self.responses: dict[str, Any] = {
            "ec2 describe-nat-gateways": {"NatGateways": [{"State": "deleted"}]},
            "eks describe-cluster": Reply(returncode=254, stderr="ResourceNotFoundException"),
            "elbv2 describe-load-balancers": Reply(returncode=254, stderr="LoadBalancerNotFound"),
            "kms describe-key": {"KeyMetadata": {"KeyState": "PendingDeletion"}},
            "iam list-roles": {"Roles": []},
            "iam list-role-tags": {"Tags": []},
            "secretsmanager list-secrets": {"SecretList": []},
            "logs describe-log-groups": {"logGroups": []},
            "logs list-tags-for-resource": {"tags": {}},
            "ssm get-parameters-by-path": {"Parameters": []},
            "cloudwatch describe-alarms": {"MetricAlarms": []},
        }

    def __call__(self, args: list[str]) -> Reply | Any:
        key = " ".join(args[1:3])
        if key == "resourcegroupstaggingapi get-resources":
            self.queries.append(args)
            arns = self.elb_only if "elasticloadbalancing:loadbalancer" in args else self.tagged
            return {"ResourceTagMappingList": [{"ResourceARN": arn} for arn in arns]}
        answer = self.responses[key]
        return answer(args) if callable(answer) else answer


@pytest.fixture
def account(cli: FakeCli) -> Account:
    acc = Account()
    for key in ["resourcegroupstaggingapi get-resources", *acc.responses]:
        cli.on(key, acc)
    return acc


def args(**extra: Any) -> argparse.Namespace:
    base = {"repo_name": REPO_NAME, "env": "dev", "profile": None, "region": "us-east-2", "context": "oecalc"}
    return argparse.Namespace(**{**base, **extra})


def run_main(*extra: str) -> int:
    return int(check.main(["--repo-name", REPO_NAME, "--env", "dev", *extra]))


def test_an_empty_environment_is_clean(account: Account, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_main() == 0
    assert "LEFT OVER: 0" in capsys.readouterr().out


def test_tombstones_and_pending_key_do_not_count(account: Account, capsys: pytest.CaptureFixture[str]) -> None:
    account.tagged = [NAT_ARN, ALB_ARN, KEY_ARN]
    assert run_main() == 0
    out = capsys.readouterr().out
    assert "Tombstones already gone (not an error; the tag index keeps them for a while): 2" in out
    assert "Expected residues (not an error): 1" in out
    assert "PendingDeletion" in out


def test_a_live_nat_gateway_and_an_enabled_key_are_left_over(
    account: Account, capsys: pytest.CaptureFixture[str]
) -> None:
    account.tagged = [NAT_ARN, KEY_ARN]
    account.responses["ec2 describe-nat-gateways"] = {"NatGateways": [{"State": "available"}]}
    account.responses["kms describe-key"] = {"KeyMetadata": {"KeyState": "Enabled"}}
    assert run_main() == 1
    out = capsys.readouterr().out
    assert "tagged resource: ec2:natgateway/nat-1" in out
    assert "kms key: kms:key/1111 (Enabled)" in out


def test_a_live_load_balancer_is_left_over(account: Account) -> None:
    account.tagged = [ALB_ARN]
    account.responses["elbv2 describe-load-balancers"] = {"LoadBalancers": [{"State": {"Code": "active"}}]}
    assert run_main() == 1


def test_unknown_resource_types_are_never_stale(account: Account, capsys: pytest.CaptureFixture[str]) -> None:
    account.tagged = [TOPIC_ARN]
    assert run_main() == 1
    assert "tagged resource: sns:sns-useast2-oecalc-eks-alerts-dev" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("rest", "key", "empty", "live"),
    [
        ("subnet/subnet-1", "ec2 describe-subnets", {"Subnets": []}, {"Subnets": [{}]}),
        (
            "security-group/sg-1",
            "ec2 describe-security-groups",
            {"SecurityGroups": []},
            {"SecurityGroups": [{}]},
        ),
        ("elastic-ip/eipalloc-1", "ec2 describe-addresses", {"Addresses": []}, {"Addresses": [{}]}),
        ("security-group-rule/sgr-1", "ec2 describe-security-group-rules", {}, {"SecurityGroupRules": [{}]}),
        (
            "vpc-endpoint/vpce-1",
            "ec2 describe-vpc-endpoints",
            {"VpcEndpoints": [{"State": "deleted"}]},
            {"VpcEndpoints": [{"State": "available"}]},
        ),
    ],
)
def test_ec2_kinds_are_stale_only_when_gone(cli: FakeCli, rest: str, key: str, empty: Any, live: Any) -> None:
    arn = f"arn:aws:ec2:us-east-2:{ACCT}:{rest}"
    cli.on(key, empty)
    assert check.is_stale(arn, None, "us-east-2") is True
    cli.on(key, live)
    assert check.is_stale(arn, None, "us-east-2") is False


def test_unlisted_ec2_kinds_and_plain_names_are_never_stale() -> None:
    assert check.is_stale(f"arn:aws:ec2:us-east-2:{ACCT}:capacity-reservation/cr-1", None, "us-east-2") is False
    assert check.short("not-an-arn") == "not-an-arn"


def test_target_groups_follow_the_load_balancer_rule(cli: FakeCli) -> None:
    arn = f"arn:aws:elasticloadbalancing:us-east-2:{ACCT}:targetgroup/k8s-x/abc"
    cli.on("elbv2 describe-target-groups", {"TargetGroups": []})
    assert check.is_stale(arn, None, "us-east-2") is True
    cli.on("elbv2 describe-target-groups", {"TargetGroups": [{}]})
    assert check.is_stale(arn, None, "us-east-2") is False
    assert (
        check.is_stale(f"arn:aws:elasticloadbalancing:us-east-2:{ACCT}:listener/app/x/y/z", None, "us-east-2") is False
    )


def test_untagged_kinds_of_this_project_are_found_by_the_naming_convention(
    account: Account, capsys: pytest.CaptureFixture[str]
) -> None:
    account.responses["cloudwatch describe-alarms"] = {
        "MetricAlarms": [
            {"AlarmName": "alrm-useast2-oecalc-eks-alb-5xx-dev"},
            {"AlarmName": "alrm-useast2-platform-nodes-in-service-dev"},
            {"AlarmName": "alrm-useast2-oecalc-ecs-alb-5xx-dev"},
        ]
    }
    account.responses["iam list-roles"] = {
        "Roles": [
            {"RoleName": "iamr-useast2-oecalc-eks-nat-fnc-dev"},
            {"RoleName": "iamr-useast2-oecalc-eks-other-dev"},
            {"RoleName": "iamr-useast2-oecalc-ecs-task-dev"},
        ]
    }
    account.responses["iam list-role-tags"] = lambda command: (
        {"Tags": [{"Key": "repo-name", "Value": "someone-else"}]}
        if "other" in command[command.index("--role-name") + 1]
        else {"Tags": []}
    )
    account.responses["secretsmanager list-secrets"] = {
        "SecretList": [
            {"Name": "sm-useast2-oecalc-eks-app-dev"},
            {"Name": "sm-useast2-oecalc-eks-old-dev", "DeletedDate": 1},
            {"Name": "sm-useast2-oecalc-eks-foreign-dev", "Tags": [{"Key": "repo-name", "Value": "x"}]},
        ]
    }
    account.responses["logs describe-log-groups"] = {
        "logGroups": [
            {
                "logGroupName": "/aws/lambda/fnc-useast2-oecalc-eks-nat-dev",
                "arn": "arn:aws:logs:r:a:log-group:/aws/lambda/x:*",
            },
            {
                "logGroupName": "/aws/rds/proxy/rdsp-useast2-oecalc-eks-dev",
                "arn": "arn:aws:logs:r:a:log-group:/aws/eks/x:*",
            },
            {
                "logGroupName": "/aws/lambda/fnc-useast2-oecalc-ecs-x-dev",
                "arn": "arn:aws:logs:r:a:log-group:/y:*",
            },
        ]
    }
    paths = {
        "/oecalc/dev/api-backends/eks": [{"Name": "/oecalc/dev/api-backends/eks/dns-name"}],
        "/oecalc/dev/gitops-values": [{"Name": "/oecalc/dev/gitops-values/image.repository"}],
        "/oecalc-eks/dev": [{"Name": "/oecalc-eks/dev/security/data-key-arn"}],
    }
    account.responses["ssm get-parameters-by-path"] = lambda command: {
        "Parameters": paths[command[command.index("--path") + 1]]
    }
    assert run_main() == 1
    out = capsys.readouterr().out
    assert "alarm: alrm-useast2-oecalc-eks-alb-5xx-dev" in out
    assert "alrm-useast2-platform" not in out
    assert "ecs" not in out
    assert "iam role: iamr-useast2-oecalc-eks-nat-fnc-dev" in out
    assert "other-dev" not in out
    assert "secret: sm-useast2-oecalc-eks-app-dev" in out
    assert "sm-useast2-oecalc-eks-old-dev" in out
    assert "(scheduled for deletion)" in out
    assert "foreign" not in out
    assert "log group: /aws/lambda/fnc-useast2-oecalc-eks-nat-dev" in out
    assert "log group: /aws/rds/proxy/rdsp-useast2-oecalc-eks-dev" in out
    assert "ssm parameter: /oecalc/dev/api-backends/eks/dns-name" in out
    assert "ssm parameter: /oecalc/dev/gitops-values/image.repository" in out
    assert "ssm parameter: /oecalc-eks/dev/security/data-key-arn" in out


def test_a_check_without_permission_is_reported_as_skipped(
    account: Account, capsys: pytest.CaptureFixture[str]
) -> None:
    account.responses["cloudwatch describe-alarms"] = Reply(returncode=254, stderr="AccessDeniedException")
    assert run_main() == 3
    out = capsys.readouterr().out
    assert "SKIPPED (not verified): cloudwatch alarms" in out and "INCOMPLETE" in out


def test_a_failing_read_gives_exit_code_2(account: Account, capsys: pytest.CaptureFixture[str]) -> None:
    account.responses["secretsmanager list-secrets"] = Reply(returncode=1, stderr=f"Throttled for account {ACCT}")
    assert run_main() == 2
    out = capsys.readouterr().out
    assert "cannot complete the check" in out
    assert ACCT not in out


def test_retries_wait_and_check_again(account: Account, monkeypatch: pytest.MonkeyPatch) -> None:
    account.tagged = [TOPIC_ARN]
    sleeps: list[int] = []
    monkeypatch.setattr("time.sleep", sleeps.append)
    assert run_main("--retries", "3", "--wait", "7") == 1
    assert sleeps == [7, 7]


def test_a_profile_is_passed_to_the_cli(account: Account, cli: FakeCli) -> None:
    run_main("--profile", "p")
    assert all(c[-2:] == ["--profile", "p"] for c in cli.calls)


def test_the_check_only_makes_read_calls(account: Account, cli: FakeCli) -> None:
    account.tagged = [NAT_ARN]
    run_main()
    verbs = {c[2].split("-")[0] for c in cli.calls}
    assert verbs <= {"get", "describe", "list"}


def test_collect_reports_json_errors_as_exit_2(account: Account, cli: FakeCli) -> None:
    cli.on("resourcegroupstaggingapi get-resources", Reply("not json"))
    assert run_main() == 2


def test_no_aws_stdout_is_an_empty_answer(cli: FakeCli) -> None:
    cli.on("sts get-caller-identity", Reply(""))
    assert check.aws(["sts", "get-caller-identity"], None, "us-east-2") == {}


def test_project_name_rule() -> None:
    assert check.is_project_name("sm-useast2-oecalc-eks-app-dev", "oecalc", "-dev")
    assert check.is_project_name("/aws/rds/proxy/rdsp-useast2-oecalc-eks-dev", "oecalc", "-dev")
    assert not check.is_project_name("sm-useast2-oecalc-ecs-app-dev", "oecalc", "-dev")
    assert not check.is_project_name("sm-useast2-oecalc-eks-app-prod", "oecalc", "-dev")


def ec2_arn(rest: str) -> str:
    return f"arn:aws:ec2:us-east-2:{ACCT}:{rest}"


def rds_arn(rest: str) -> str:
    return f"arn:aws:rds:us-east-2:{ACCT}:{rest}"


NOT_FOUND = Reply(returncode=254, stderr="An error occurred (InvalidInstanceID.NotFound)")


@pytest.mark.parametrize(
    ("rest", "key", "gone", "live"),
    [
        (
            "instance/i-1",
            "ec2 describe-instances",
            {"Reservations": [{"Instances": [{"State": {"Name": "terminated"}}]}]},
            {"Reservations": [{"Instances": [{"State": {"Name": "running"}}]}]},
        ),
        (
            "instance/i-1",
            "ec2 describe-instances",
            NOT_FOUND,
            {"Reservations": [{"Instances": [{"State": {"Name": "stopped"}}]}]},
        ),
        ("volume/vol-1", "ec2 describe-volumes", {"Volumes": []}, {"Volumes": [{"State": "available"}]}),
        ("volume/vol-1", "ec2 describe-volumes", NOT_FOUND, {"Volumes": [{"State": "in-use"}]}),
        (
            "volume/vol-1",
            "ec2 describe-volumes",
            {"Volumes": [{"State": "deleted"}]},
            {"Volumes": [{"State": "creating"}]},
        ),
        (
            "network-interface/eni-1",
            "ec2 describe-network-interfaces",
            NOT_FOUND,
            {"NetworkInterfaces": [{"Status": "in-use"}]},
        ),
        (
            "network-interface/eni-1",
            "ec2 describe-network-interfaces",
            {"NetworkInterfaces": []},
            {"NetworkInterfaces": [{}]},
        ),
        ("launch-template/lt-1", "ec2 describe-launch-templates", NOT_FOUND, {"LaunchTemplates": [{}]}),
        ("snapshot/snap-1", "ec2 describe-snapshots", NOT_FOUND, {"Snapshots": [{}]}),
        ("network-acl/acl-1", "ec2 describe-network-acls", {"NetworkAcls": []}, {"NetworkAcls": [{}]}),
    ],
)
def test_instances_volumes_and_interfaces_are_stale_only_when_gone(
    cli: FakeCli, rest: str, key: str, gone: Any, live: Any
) -> None:
    cli.on(key, gone)
    assert check.is_stale(ec2_arn(rest), None, "us-east-2") is True
    cli.on(key, live)
    assert check.is_stale(ec2_arn(rest), None, "us-east-2") is False


def test_a_describe_error_other_than_not_found_is_not_hidden(cli: FakeCli) -> None:
    cli.on("ec2 describe-instances", Reply(returncode=254, stderr="UnauthorizedOperation"))
    assert check.is_stale(ec2_arn("instance/i-1"), None, "us-east-2") is False


@pytest.mark.parametrize(
    ("rest", "key", "answer_key"),
    [
        ("db:rdsi-x", "rds describe-db-instances", "DBInstances"),
        ("cluster:c-x", "rds describe-db-clusters", "DBClusters"),
        ("subgrp:sg-x", "rds describe-db-subnet-groups", "DBSubnetGroups"),
        ("pg:pg-x", "rds describe-db-parameter-groups", "DBParameterGroups"),
        ("db-proxy:prx-x", "rds describe-db-proxies", "DBProxies"),
        ("snapshot:snap-x", "rds describe-db-snapshots", "DBSnapshots"),
    ],
)
def test_rds_kinds_are_stale_when_not_found_and_left_when_present(
    cli: FakeCli, rest: str, key: str, answer_key: str
) -> None:
    cli.on(key, Reply(returncode=254, stderr="An error occurred (DBInstanceNotFound)"))
    assert check.is_stale(rds_arn(rest), None, "us-east-2") is True
    cli.on(key, {answer_key: [{}]})
    assert check.is_stale(rds_arn(rest), None, "us-east-2") is False
    assert check.is_stale(rds_arn("unknown-kind:x"), None, "us-east-2") is False


def test_rds_target_group_is_stale_when_its_proxy_is_gone(cli: FakeCli) -> None:
    arn = rds_arn("target-group:prx-tg-1")
    cli.on("rds describe-db-proxies", {"DBProxies": []})
    assert check.is_stale(arn, None, "us-east-2") is True
    cli.on("rds describe-db-proxies", {"DBProxies": [{"DBProxyName": "rdsp-x"}]})
    cli.on("rds describe-db-proxy-target-groups", Reply(returncode=254, stderr="DBProxyNotFoundFault"))
    assert check.is_stale(arn, None, "us-east-2") is True
    cli.on("rds describe-db-proxy-target-groups", {"TargetGroups": [{"TargetGroupArn": arn}]})
    assert check.is_stale(arn, None, "us-east-2") is False
    cli.on("rds describe-db-proxy-target-groups", {"TargetGroups": [{"TargetGroupArn": "other"}]})
    assert check.is_stale(arn, None, "us-east-2") is True


def test_gone_instance_and_volume_do_not_count_in_the_report(account: Account, cli: FakeCli) -> None:
    account.tagged = [ec2_arn("instance/i-1"), ec2_arn("volume/vol-1"), rds_arn("target-group:prx-tg-1")]
    cli.on("ec2 describe-instances", NOT_FOUND)
    cli.on("ec2 describe-volumes", {"Volumes": []})
    cli.on("rds describe-db-proxies", {"DBProxies": []})
    assert run_main() == 0
    cli.on("ec2 describe-volumes", {"Volumes": [{"State": "available"}]})
    assert run_main() == 1


def test_the_proxy_log_group_is_reported_only_while_it_exists(
    account: Account, capsys: pytest.CaptureFixture[str]
) -> None:
    name = "/aws/rds/proxy/rdsp-useast2-oecalc-eks-dev"
    account.responses["logs describe-log-groups"] = {
        "logGroups": [{"logGroupName": name, "arn": f"arn:aws:logs:us-east-2:{ACCT}:log-group:{name}:*"}]
    }
    assert run_main() == 1
    assert f"log group: {name}" in capsys.readouterr().out
    account.responses["logs describe-log-groups"] = {"logGroups": []}
    assert run_main() == 0


def test_every_printed_line_passes_the_redaction_filter(account: Account, capsys: pytest.CaptureFixture[str]) -> None:
    account.responses["cloudwatch describe-alarms"] = {
        "MetricAlarms": [{"AlarmName": "alrm-useast2-oecalc-eks-123456789012-dev"}]
    }
    assert run_main() == 1
    out = capsys.readouterr().out
    assert "123456789012" not in out and "<account>" in out


# --------------------------------------------------------------------------- review fixes: load balancer discriminator
def test_a_load_balancer_without_the_env_type_tag_is_still_found(
    account: Account, capsys: pytest.CaptureFixture[str]
) -> None:
    account.elb_only = [ALB_ARN]  # the ingress class stamps repo-name but not env-type
    account.responses["elbv2 describe-load-balancers"] = {"LoadBalancers": [{"State": {"Code": "active"}}]}
    assert run_main() == 1
    assert "tagged resource: elasticloadbalancing:loadbalancer/app/k8s-x/abc" in capsys.readouterr().out


def test_only_the_load_balancer_query_drops_the_env_type_filter(account: Account) -> None:
    assert run_main() == 0
    general, balancers = account.queries
    assert "Key=env-type,Values=dev" in general and "--resource-type-filters" not in general
    assert "Key=env-type,Values=dev" not in balancers and "Key=repo-name,Values=" + REPO_NAME in balancers
    assert balancers[balancers.index("--resource-type-filters") + 1 :][:2] == [
        "elasticloadbalancing:loadbalancer",
        "elasticloadbalancing:targetgroup",
    ]


def test_a_resource_listed_by_both_queries_is_reported_once(
    account: Account, capsys: pytest.CaptureFixture[str]
) -> None:
    account.tagged = [ALB_ARN]
    account.elb_only = [ALB_ARN]
    account.responses["elbv2 describe-load-balancers"] = {"LoadBalancers": [{"State": {"Code": "active"}}]}
    assert run_main() == 1
    assert capsys.readouterr().out.count("tagged resource: elasticloadbalancing") == 1


def test_the_check_is_for_the_dev_destroy_only(account: Account, capsys: pytest.CaptureFixture[str]) -> None:
    assert check.main(["--repo-name", REPO_NAME, "--env", "prod"]) == 2
    assert "dev" in capsys.readouterr().out
    assert not account.queries


def test_a_reserved_secret_name_blocks_and_both_alarm_prefixes_are_found(
    account: Account, capsys: pytest.CaptureFixture[str]
) -> None:
    account.responses["secretsmanager list-secrets"] = {
        "SecretList": [{"Name": "sm-useast2-oecalc-eks-app-dev", "DeletedDate": 1}]
    }
    account.responses["cloudwatch describe-alarms"] = {
        "MetricAlarms": [{"AlarmName": f"{p}-useast2-oecalc-eks-alb-5xx-dev"} for p in ("alm", "alrm")]
    }
    assert run_main() == 1
    out = capsys.readouterr().out
    assert "LEFT OVER: 3" in out and "secret: sm-useast2-oecalc-eks-app-dev (scheduled for deletion)" in out


@pytest.mark.parametrize(
    ("reply", "code", "text"),
    [
        (Reply(returncode=254, stderr="ResourceNotFoundException"), 0, "Secret name free"),
        ({"Name": "x"}, 1, "already exists with no owner"),
        ({"Name": "x", "DeletedDate": "2026-01-01"}, 1, "still reserved"),
        (Reply(returncode=254, stderr="AccessDeniedException"), 2, "cannot complete"),
    ],
)
def test_the_secret_names_before_the_first_apply(
    account: Account,
    cli: FakeCli,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    reply: Any,
    code: int,
    text: str,
) -> None:
    sleeps: list[int] = []
    monkeypatch.setattr("post_destroy_check.time.sleep", sleeps.append)
    cli.on("secretsmanager describe-secret", lambda command: reply)
    assert run_main("--secret-names") == code
    assert text in capsys.readouterr().out
    assert sum(sleeps) == (19 * 30 if text == "still reserved" else 0)
    assert not account.queries  # only the two names are read


@pytest.mark.parametrize(("state", "code"), [("Enabled", 0), ("Disabled", 1), ("PendingDeletion", 1)])
def test_the_history_stack_table_and_key_are_kept_on_purpose_only_with_a_usable_key(
    account: Account, capsys: pytest.CaptureFixture[str], state: str, code: int
) -> None:
    base = "useast2-oecalc-eks-history-dev"
    account.tagged = [
        f"arn:aws:cloudformation:us-east-2:{ACCT}:stack/stk-{base}/1",
        f"arn:aws:dynamodb:us-east-2:{ACCT}:table/tb-{base}",
        KEY_ARN,
    ]
    account.responses["kms describe-key"] = {"KeyMetadata": {"Arn": KEY_ARN, "KeyState": state}}
    assert run_main() == code
    out = capsys.readouterr().out
    assert ("Kept on purpose: 3" in out and "LEFT OVER: 0" in out) is (state == "Enabled")
    if state == "Enabled":  # Terraform: no stack, the table and the key
        account.tagged = account.tagged[1:]
        assert run_main() == 0 and "Kept on purpose: 2" in capsys.readouterr().out
    account.tagged = [f"arn:aws:dynamodb:us-east-2:{ACCT}:table/tb-useast2-oecalc-eks-other-dev"]
    assert run_main() == 1  # anything else is still left over
