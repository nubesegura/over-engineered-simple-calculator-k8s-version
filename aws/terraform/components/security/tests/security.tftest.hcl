# Offline: the AWS provider is mocked, nothing is created.
mock_provider "aws" {
  mock_data "aws_region" {
    defaults = { region = "us-east-2" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws", dns_suffix = "amazonaws.com" }
  }
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111122223333" }
  }
  mock_resource "aws_kms_key" {
    defaults = { arn = "arn:aws:kms:us-east-2:111122223333:key/00000000-0000-0000-0000-000000000000" }
  }
  mock_resource "aws_sns_topic" {
    defaults = { arn = "arn:aws:sns:us-east-2:111122223333:sns-mock" }
  }
  mock_resource "aws_secretsmanager_secret" {
    defaults = { arn = "arn:aws:secretsmanager:us-east-2:111122223333:secret:sm-mock-AbC123" }
  }
}

variables {
  context                     = "oecalc"
  region_code                 = "useast2"
  env_type                    = "dev"
  kms_deletion_window_days    = 7
  secret_recovery_window_days = 0
  log_retention_days          = 14
  log_deletion_protection     = false
  alert_email                 = "alerts@unit.localdomain"
}

run "key_topic_and_secrets" {
  command = apply

  assert {
    condition = (
      module.key.alias_name == "alias/kms-useast2-oecalc-eks-dev" &&
      module.key.effective_settings.rotation && module.key.effective_settings.deletion_window_days == 7 &&
      module.key.effective_settings.description == "Data key of oecalc eks (dev): RDS, S3, SQS, SNS, ECR, secrets, logs"
    )
    error_message = "Key name and settings must equal security.yaml."
  }

  assert {
    condition = (
      join(",", module.key.effective_settings.via_services) == join(",", [for s in ["rds", "secretsmanager", "s3", "sqs", "sns", "ecr"] : "${s}.us-east-2.amazonaws.com"]) &&
      join(",", module.key.effective_settings.service_producers) == "cloudwatch.amazonaws.com,s3.amazonaws.com"
    )
    error_message = "The key is used through six services and by two producers, without EventBridge."
  }

  assert {
    condition = join(",", local.key_log_group_arns) == join(",", [
      "arn:aws:logs:us-east-2:111122223333:log-group:/aws/rds/proxy/rdsp-useast2-oecalc-eks-dev",
      "arn:aws:logs:us-east-2:111122223333:log-group:/aws/lambda/fnc-useast2-oecalc-eks-db-rotation-dev",
      "arn:aws:logs:us-east-2:111122223333:log-group:lg-useast2-oecalc-eks-pods-dev",
    ])
    error_message = "The Logs service may use the key for the three log groups of this repository only."
  }

  assert {
    condition = (
      module.alerts.topic_name == "sns-useast2-oecalc-eks-alerts-dev" &&
      module.alerts.effective_settings.kms_key_id == module.key.key_arn &&
      module.alerts.effective_settings.policy_id == "AlertsTopicPolicy" &&
      join(",", module.alerts.effective_settings.policy_sids) == "AllowCloudWatchAlarms,DenyInsecureTransport" &&
      module.alerts.effective_settings.has_subscription
    )
    error_message = "Encrypted topic, alarms may publish, TLS only, e-mail subscribed."
  }

  assert {
    condition = (
      output.app_secret_name == "sm-useast2-oecalc-eks-app-dev" &&
      output.cursor_secret_name == "sm-useast2-oecalc-eks-cursor-dev"
    )
    error_message = "Secret names must equal database.yaml."
  }
}

run "pods_log_group" {
  command = apply

  assert {
    condition = (
      aws_cloudwatch_log_group.pods.name == "lg-useast2-oecalc-eks-pods-dev" && aws_cloudwatch_log_group.pods.retention_in_days == 14 &&
      aws_cloudwatch_log_group.pods.kms_key_id == module.key.key_arn && !aws_cloudwatch_log_group.pods.deletion_protection_enabled &&
      aws_ssm_parameter.pods_log_group_name.name == "/oecalc-eks/dev/security/pods-log-group-name" &&
      nonsensitive(aws_ssm_parameter.pods_log_group_name.value) == aws_cloudwatch_log_group.pods.name
    )
    error_message = "Log group and parameter must equal security.yaml."
  }
}

run "dynamodb_has_no_application_secret" {
  command = apply

  variables {
    data_store = "dynamodb"
  }

  assert {
    condition     = length(module.app_secret) == 0 && output.app_secret_arn == "" && output.cursor_secret_name == "sm-useast2-oecalc-eks-cursor-dev"
    error_message = "With dynamodb only the cursor secret exists."
  }
}
