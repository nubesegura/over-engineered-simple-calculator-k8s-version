# Offline: the AWS provider is mocked, nothing is created.
mock_provider "aws" {}

variables {
  context                                = "oecalc"
  region_code                            = "useast2"
  env_type                               = "dev"
  alerts_topic_arn                       = "arn:aws:sns:us-east-2:111122223333:sns-mock"
  instance_identifier                    = "rds-mock"
  proxy_name                             = "rdsp-mock"
  ingest_queue_name                      = "sqs-mock"
  dead_letter_queue_name                 = "sqs-mock-dlq"
  alb_5xx_threshold                      = 5
  rds_free_storage_bytes_threshold       = 2147483648
  rds_connections_threshold              = 80
  rds_cpu_percent_threshold              = 80
  rds_freeable_memory_bytes_threshold    = 134217728
  queue_oldest_message_seconds_threshold = 900
  latency_p99_seconds_threshold          = 1
  latency_low_sample_rule                = "evaluate"
  load_balancer_dimension                = "app/mock/0000000000000000"
  target_group_dimensions = {
    add     = "targetgroup/add/0000000000000000"
    sub     = "targetgroup/sub/0000000000000000"
    mul     = "targetgroup/mul/0000000000000000"
    div     = "targetgroup/div/0000000000000000"
    history = "targetgroup/history/0000000000000000"
  }
}

run "fifteen_alarms" {
  command = apply

  assert {
    condition = module.alarms.effective_settings.alarm_count == 15 && join(",", sort(values(module.alarms.alarm_names))) == join(",", sort([
      for name in [
        "healthy-hosts-add", "healthy-hosts-sub", "healthy-hosts-mul", "healthy-hosts-div", "healthy-hosts-history",
        "alb-5xx", "target-5xx", "rds-free-storage", "rds-connections", "rds-cpu", "rds-memory", "proxy-auth-errors",
        "proxy-db-errors", "ingest-dlq", "ingest-queue-age",
      ] : "alrm-useast2-oecalc-eks-${name}-dev"
    ]))
    error_message = "The 15 alarms of alarms.yaml."
  }

  assert {
    condition = join(";", [for k in sort(keys(local.fixed_alarms)) : join("|", [
      k, local.alarms[k].metric.metric_name, local.alarms[k].metric.statistic, local.alarms[k].metric.period,
      local.alarms[k].evaluation_periods, local.alarms[k].comparison_operator, local.alarms[k].threshold, local.alarms[k].treat_missing_data,
      ])]) == join(";", [
      "alb-5xx|HTTPCode_ELB_5XX_Count|Sum|300|1|GreaterThanOrEqualToThreshold|5|notBreaching",
      "ingest-dlq|ApproximateNumberOfMessagesVisible|Maximum|300|1|GreaterThanThreshold|0|notBreaching",
      "ingest-queue-age|ApproximateAgeOfOldestMessage|Maximum|300|1|GreaterThanThreshold|900|notBreaching",
      "proxy-auth-errors|ClientConnectionsSetupFailedAuth|Sum|300|1|GreaterThanOrEqualToThreshold|5|notBreaching",
      "proxy-db-errors|DatabaseConnectionsSetupFailed|Sum|300|1|GreaterThanOrEqualToThreshold|5|notBreaching",
      "rds-connections|DatabaseConnections|Maximum|300|2|GreaterThanThreshold|80|notBreaching",
      "rds-cpu|CPUUtilization|Average|300|3|GreaterThanOrEqualToThreshold|80|notBreaching",
      "rds-free-storage|FreeStorageSpace|Minimum|300|1|LessThanThreshold|2147483648|breaching",
      "rds-memory|FreeableMemory|Minimum|300|3|LessThanThreshold|134217728|notBreaching",
      "target-5xx|HTTPCode_Target_5XX_Count|Sum|300|1|GreaterThanOrEqualToThreshold|5|notBreaching",
    ])
    error_message = "Metrics and thresholds must equal alarms.yaml."
  }

  assert {
    condition = alltrue([
      for service, group in var.target_group_dimensions : (
        local.alarms["healthy-hosts-${service}"].metric.dimensions.TargetGroup == group &&
        local.alarms["healthy-hosts-${service}"].metric.dimensions.LoadBalancer == var.load_balancer_dimension &&
        local.alarms["healthy-hosts-${service}"].metric.period == 60 && local.alarms["healthy-hosts-${service}"].evaluation_periods == 3 &&
        local.alarms["healthy-hosts-${service}"].treat_missing_data == "breaching" &&
        local.alarms["healthy-hosts-${service}"].metric.metric_name == "HealthyHostCount" &&
        local.alarms["healthy-hosts-${service}"].metric.statistic == "Minimum" &&
        local.alarms["healthy-hosts-${service}"].comparison_operator == "LessThanThreshold" &&
        local.alarms["healthy-hosts-${service}"].threshold == 1
      )
    ])
    error_message = "Each target group has its healthy hosts alarm."
  }

  assert {
    condition = jsonencode({ for k, a in local.fixed_alarms : k => a.metric.dimensions }) == jsonencode(merge(
      { for k in ["alb-5xx", "target-5xx"] : k => { LoadBalancer = var.load_balancer_dimension } },
      { for k in ["rds-free-storage", "rds-connections", "rds-cpu", "rds-memory"] : k => { DBInstanceIdentifier = var.instance_identifier } },
      { for k in ["proxy-auth-errors", "proxy-db-errors"] : k => { ProxyName = var.proxy_name } },
      { "ingest-dlq" = { QueueName = var.dead_letter_queue_name }, "ingest-queue-age" = { QueueName = var.ingest_queue_name } },
    ))
    error_message = "Each alarm watches its own target."
  }
}

run "latency_alarm" {
  command = apply

  assert {
    condition = (
      length(output.alarm_names) == 16 &&
      aws_cloudwatch_metric_alarm.latency_p99.alarm_name == "alrm-useast2-oecalc-eks-latency-p99-dev" &&
      aws_cloudwatch_metric_alarm.latency_p99.extended_statistic == "p99" && aws_cloudwatch_metric_alarm.latency_p99.metric_name == "TargetResponseTime" &&
      aws_cloudwatch_metric_alarm.latency_p99.evaluate_low_sample_count_percentiles == "evaluate" &&
      aws_cloudwatch_metric_alarm.latency_p99.period == 300 && aws_cloudwatch_metric_alarm.latency_p99.evaluation_periods == 3 &&
      aws_cloudwatch_metric_alarm.latency_p99.datapoints_to_alarm == 2 && aws_cloudwatch_metric_alarm.latency_p99.threshold == 1 &&
      aws_cloudwatch_metric_alarm.latency_p99.comparison_operator == "GreaterThanThreshold" &&
      aws_cloudwatch_metric_alarm.latency_p99.treat_missing_data == "notBreaching" &&
      aws_cloudwatch_metric_alarm.latency_p99.dimensions == tomap({ LoadBalancer = var.load_balancer_dimension }) &&
      aws_cloudwatch_metric_alarm.latency_p99.alarm_actions == toset([var.alerts_topic_arn])
    )
    error_message = "The latency alarm must equal alarms.yaml."
  }
}

run "dynamodb_alarms" {
  command = apply

  variables {
    data_store          = "dynamodb"
    instance_identifier = ""
    proxy_name          = ""
    history_table_name  = "tb-useast2-oecalc-eks-history-dev"
  }

  assert {
    condition = length(output.alarm_names) == 12 && alltrue([for name, metric in { read = "ReadThrottleEvents", write = "WriteThrottleEvents" } : (
      local.alarms["history-${name}-throttles"].metric.metric_name == metric &&
      local.alarms["history-${name}-throttles"].metric.dimensions.TableName == var.history_table_name &&
      local.alarms["history-${name}-throttles"].threshold == 0
    )]) && !anytrue([for k in keys(local.alarms) : startswith(k, "rds-") || startswith(k, "proxy-")])
    error_message = "12 alarms: the table throttles instead of the database and the proxy."
  }
}
