# The application alarms of alarms.yaml: target groups, load balancer and latency, ingestion queues and the store
# (database and proxy, 16 alarms; or history table, 12 alarms). The load balancer and target group dimensions exist only after the release and arrive from the pipeline.
locals {
  healthy_hosts = {
    for service, group in var.target_group_dimensions : "healthy-hosts-${service}" => {
      descriptor          = "eks-healthy-hosts-${service}"
      description         = "The ${service} target group has no healthy pod behind the load balancer"
      comparison_operator = "LessThanThreshold"
      threshold           = 1
      evaluation_periods  = 3
      treat_missing_data  = "breaching"
      metric = {
        namespace   = "AWS/ApplicationELB"
        metric_name = "HealthyHostCount"
        statistic   = "Minimum"
        period      = 60
        dimensions  = { TargetGroup = group, LoadBalancer = var.load_balancer_dimension }
      }
    }
  }

  dimension_sets = {
    load_balancer = { LoadBalancer = var.load_balancer_dimension }
    database      = { DBInstanceIdentifier = var.instance_identifier }
    proxy         = { ProxyName = var.proxy_name }
    ingest        = { QueueName = var.ingest_queue_name }
    dead_letter   = { QueueName = var.dead_letter_queue_name }
    history       = { TableName = var.history_table_name }
  }

  # Dimension sets that belong to the other store.
  absent_sets = var.data_store == "postgres" ? ["history"] : ["database", "proxy"]

  # name = [namespace, metric, statistic, period, evaluations, operator, threshold, missing data, dimensions, description]
  rows = {
    "alb-5xx"                 = ["AWS/ApplicationELB", "HTTPCode_ELB_5XX_Count", "Sum", 300, 1, "GreaterThanOrEqualToThreshold", var.alb_5xx_threshold, "notBreaching", "load_balancer", "The load balancer itself returned 5XX responses (5 minutes)"]
    "target-5xx"              = ["AWS/ApplicationELB", "HTTPCode_Target_5XX_Count", "Sum", 300, 1, "GreaterThanOrEqualToThreshold", var.alb_5xx_threshold, "notBreaching", "load_balancer", "The pods returned 5XX responses through the load balancer (5 minutes)"]
    "rds-free-storage"        = ["AWS/RDS", "FreeStorageSpace", "Minimum", 300, 1, "LessThanThreshold", var.rds_free_storage_bytes_threshold, "breaching", "database", "The database is running out of storage"]
    "rds-connections"         = ["AWS/RDS", "DatabaseConnections", "Maximum", 300, 2, "GreaterThanThreshold", var.rds_connections_threshold, "notBreaching", "database", "The database has too many connections"]
    "rds-cpu"                 = ["AWS/RDS", "CPUUtilization", "Average", 300, 3, "GreaterThanOrEqualToThreshold", var.rds_cpu_percent_threshold, "notBreaching", "database", "The database CPU is high for 15 minutes"]
    "rds-memory"              = ["AWS/RDS", "FreeableMemory", "Minimum", 300, 3, "LessThanThreshold", var.rds_freeable_memory_bytes_threshold, "notBreaching", "database", "The database is low on freeable memory"]
    "proxy-auth-errors"       = ["AWS/RDS", "ClientConnectionsSetupFailedAuth", "Sum", 300, 1, "GreaterThanOrEqualToThreshold", 5, "notBreaching", "proxy", "Clients failed to authenticate to the database proxy (a rotated credential may not have reached the pods)"]
    "proxy-db-errors"         = ["AWS/RDS", "DatabaseConnectionsSetupFailed", "Sum", 300, 1, "GreaterThanOrEqualToThreshold", 5, "notBreaching", "proxy", "The database proxy failed to open connections to the database"]
    "ingest-dlq"              = ["AWS/SQS", "ApproximateNumberOfMessagesVisible", "Maximum", 300, 1, "GreaterThanThreshold", 0, "notBreaching", "dead_letter", "A CSV message reached the dead-letter queue: a file failed to process three times"]
    "ingest-queue-age"        = ["AWS/SQS", "ApproximateAgeOfOldestMessage", "Maximum", 300, 1, "GreaterThanThreshold", var.queue_oldest_message_seconds_threshold, "notBreaching", "ingest", "The oldest CSV message waits too long: the ingestion worker may be down"]
    "history-read-throttles"  = ["AWS/DynamoDB", "ReadThrottleEvents", "Sum", 300, 1, "GreaterThanThreshold", 0, "notBreaching", "history", "The history table throttled read requests (5 minutes)"]
    "history-write-throttles" = ["AWS/DynamoDB", "WriteThrottleEvents", "Sum", 300, 1, "GreaterThanThreshold", 0, "notBreaching", "history", "The history table throttled write requests (5 minutes)"]
  }

  fixed_alarms = {
    for name, row in local.rows : name => {
      descriptor          = "eks-${name}"
      description         = row[9]
      comparison_operator = row[5]
      threshold           = row[6]
      evaluation_periods  = row[4]
      treat_missing_data  = row[7]
      metric = {
        namespace   = row[0]
        metric_name = row[1]
        statistic   = row[2]
        period      = row[3]
        dimensions  = local.dimension_sets[row[8]]
      }
    } if !contains(local.absent_sets, row[8])
  }

  alarms = merge(local.healthy_hosts, local.fixed_alarms)
}

module "alarms" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/cloudwatch-alarm?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type

  alarms            = local.alarms
  alarm_action_arns = [var.alerts_topic_arn]
}

# Plain resource: the block accepts no percentile statistic.
resource "aws_cloudwatch_metric_alarm" "latency_p99" {
  alarm_name        = "alrm-${var.region_code}-${var.context}-eks-latency-p99-${var.env_type}"
  alarm_description = "The p99 response time of the pods was above the threshold in 2 of 3 periods of 5 minutes. When periods with few requests are ignored (prod), a fired alarm can stay in ALARM while traffic is low, and a later slow episode then sends no new e-mail."

  namespace                             = "AWS/ApplicationELB"
  metric_name                           = "TargetResponseTime"
  extended_statistic                    = "p99"
  evaluate_low_sample_count_percentiles = var.latency_low_sample_rule
  period                                = 300
  evaluation_periods                    = 3
  datapoints_to_alarm                   = 2
  threshold                             = var.latency_p99_seconds_threshold
  comparison_operator                   = "GreaterThanThreshold"
  treat_missing_data                    = "notBreaching"
  dimensions                            = { LoadBalancer = var.load_balancer_dimension }
  alarm_actions                         = [var.alerts_topic_arn]
}
