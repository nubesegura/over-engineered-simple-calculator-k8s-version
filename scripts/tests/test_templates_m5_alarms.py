"""Template tests of the alarms stack (tasks 5.5 and 5.6): YAML load, no AWS."""

from __future__ import annotations

import json
from typing import Any

import cfn_deploy
import pytest
from test_templates_m2 import REPO, env_parameters, load_cfn, of_type

ENVS = ["dev", "prod"]
TOPIC_IMPORT = "AlertsTopicArn"


@pytest.fixture(scope="module")
def alarms() -> dict[str, Any]:
    return load_cfn("alarms.yaml")


def alarm_resources(template: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {name: r["Properties"] for name, r in of_type(template, "AWS::CloudWatch::Alarm").items()}


def test_every_alarm_notifies_the_alerts_topic_and_follows_the_naming(alarms: dict[str, Any]) -> None:
    found = alarm_resources(alarms)
    # 16 and, on DynamoDB, 2 of the history table. Nodes, build failures and the reminder are the platform's
    assert len(found) == 18
    names = set()
    for logical, props in found.items():
        (action,) = props["AlarmActions"]
        assert action == {"Ref": TOPIC_IMPORT}, logical  # the topic of this repository's security stack, by SSM name
        name = props["AlarmName"]["Fn::Sub"]
        assert name.startswith("alm-${RegionCode}-${Context}-eks-") and name.endswith("-${EnvType}"), logical
        assert props["Dimensions"] and props["TreatMissingData"], logical
        names.add(name)
    assert len(names) == len(found)  # no two alarms share a name


def test_the_requested_alarms_exist_with_the_agreed_metrics(alarms: dict[str, Any]) -> None:
    found = alarm_resources(alarms)
    metrics = {(p["Namespace"], p["MetricName"]) for p in found.values()}
    assert {
        ("AWS/ApplicationELB", "HealthyHostCount"),
        ("AWS/ApplicationELB", "HTTPCode_ELB_5XX_Count"),
        ("AWS/RDS", "FreeStorageSpace"),
        ("AWS/RDS", "DatabaseConnections"),
        ("AWS/RDS", "CPUUtilization"),
        ("AWS/RDS", "ClientConnectionsSetupFailedAuth"),
        ("AWS/SQS", "ApproximateNumberOfMessagesVisible"),
    } <= metrics
    assert not {"NodesInServiceAlarm", "BuildFailuresAlarm"} & set(found)
    dlq = found["DeadLetterQueueAlarm"]
    assert dlq["Threshold"] == 0 and dlq["ComparisonOperator"] == "GreaterThanThreshold"
    assert "ingest-dlq" in json.dumps(dlq["Dimensions"])
    alb = found["LoadBalancer5xxAlarm"]
    assert alb["Period"] == 300 and alb["EvaluationPeriods"] == 1
    assert alb["ComparisonOperator"] == "GreaterThanOrEqualToThreshold"


def test_each_workload_has_its_own_healthy_host_alarm_that_fires_below_one(alarms: dict[str, Any]) -> None:
    found = alarm_resources(alarms)
    for workload in ("Add", "Sub", "Mul", "Div", "History"):
        props = found[f"HealthyHosts{workload}Alarm"]
        assert props["Threshold"] == 1 and props["ComparisonOperator"] == "LessThanThreshold"
        assert props["Statistic"] == "Minimum" and props["TreatMissingData"] == "breaching"
        dims = {d["Name"]: d["Value"] for d in props["Dimensions"]}
        assert dims == {
            "TargetGroup": {"Ref": f"TargetGroup{workload}"},
            "LoadBalancer": {"Ref": "LoadBalancerDimension"},
        }


def test_latency_alarm_watches_the_load_balancer_and_the_low_sample_rule_depends_on_the_environment(
    alarms: dict[str, Any],
) -> None:
    props = alarm_resources(alarms)["LatencyP99Alarm"]
    assert "Condition" not in alarms["Resources"]["LatencyP99Alarm"]  # present on either data store
    expected = {
        "Namespace": "AWS/ApplicationELB",
        "MetricName": "TargetResponseTime",
        "ExtendedStatistic": "p99",
        "Period": 300,
        "EvaluationPeriods": 3,
        "DatapointsToAlarm": 2,
        "ComparisonOperator": "GreaterThanThreshold",
        "TreatMissingData": "notBreaching",
        "Threshold": {"Ref": "LatencyP99SecondsThreshold"},
        "EvaluateLowSampleCountPercentile": {"Ref": "LatencyLowSampleRule"},
        "Dimensions": [{"Name": "LoadBalancer", "Value": {"Ref": "LoadBalancerDimension"}}],
    }
    assert {key: props.get(key) for key in expected} == expected
    values = {env: env_parameters(env) for env in ENVS}
    assert {env: (v["LatencyP99SecondsThreshold"], v["LatencyLowSampleRule"]) for env, v in values.items()} == {
        "dev": ("1", "evaluate"),
        "prod": ("1", "ignore"),
    }


def test_dimensions_and_thresholds_are_parameters_and_the_values_are_in_both_environment_files(
    alarms: dict[str, Any],
) -> None:
    parameters = alarms["Parameters"]
    discovered = {
        "LoadBalancerDimension",
        "TargetGroupAdd",
        "TargetGroupSub",
        "TargetGroupMul",
        "TargetGroupDiv",
        "TargetGroupHistory",
    }
    assert discovered <= set(parameters)
    assert all("Default" not in parameters[name] for name in discovered)  # a missing value stops the deployment
    for env in ENVS:
        values = env_parameters(env)
        thresholds = set(parameters) - discovered - {"EnvType", "Context", "RegionCode"}
        thresholds -= {"PostgresPresent", "HistoryTablePresent"}  # set by cfn_deploy.py, never by a file
        assert thresholds <= set(values), (env, thresholds - set(values))


def test_deploy_script_refuses_the_stack_when_a_discovered_dimension_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CFN_PARAM_TargetGroupAdd", raising=False)
    with pytest.raises(cfn_deploy.DeployError, match="no value for parameters"):
        cfn_deploy.stack_parameters("dev", REPO / "aws" / "templates" / "alarms.yaml")


def test_alarms_is_the_last_unit_and_runs_after_the_release_in_the_workflow() -> None:
    for env in ENVS:
        units = [e["unit"] for e in cfn_deploy.load_stacks(env)]
        assert units[-1] == "alarms"
    assert cfn_deploy.limit_stacks(cfn_deploy.load_stacks("dev"), None, "alarms") == [
        e for e in cfn_deploy.load_stacks("dev") if e["unit"] == "alarms"
    ]
