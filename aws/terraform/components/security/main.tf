# Customer managed key of the application, encrypted alerts topic, log group of the pods and the application secrets (the
# database one with postgres only). The secrets have no value here: the pipeline writes the first one once, and Terraform never reads or manages it.
data "aws_partition" "current" {}

data "aws_region" "current" {}

data "aws_caller_identity" "current" {}

locals {
  log_group_prefix = "arn:${data.aws_partition.current.partition}:logs:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:log-group:"

  # The only log groups the Logs service may encrypt with the key (pods, and units database and rotation), by exact name.
  pods_log_group_name = "lg-${var.region_code}-${var.context}-eks-pods-${var.env_type}"

  key_log_group_arns = [
    "${local.log_group_prefix}/aws/rds/proxy/rdsp-${var.region_code}-${var.context}-eks-${var.env_type}",
    "${local.log_group_prefix}/aws/lambda/fnc-${var.region_code}-${var.context}-eks-db-rotation-${var.env_type}",
    "${local.log_group_prefix}${local.pods_log_group_name}",
  ]
}

module "key" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/kms-key?ref=v1.0.0"

  context          = var.context
  region_code      = var.region_code
  env_type         = var.env_type
  alias_descriptor = "eks"
  name_tag         = true
  description      = "Data key of ${var.context} eks (${var.env_type}): RDS, S3, SQS, SNS, ECR, secrets, logs"

  deletion_window_days       = var.kms_deletion_window_days
  restrict_to_caller_account = true
  via_services               = ["rds", "secretsmanager", "s3", "sqs", "sns", "ecr"]
  grant_via_services         = ["rds", "secretsmanager", "ecr"]
  service_producers          = ["cloudwatch.amazonaws.com", "s3.amazonaws.com"]
  log_group_arn_patterns     = local.key_log_group_arns
}

module "alerts" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/sns-topic?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  descriptor  = "eks-alerts"
  kms_key_id  = module.key.key_arn
  policy_id   = "AlertsTopicPolicy"

  allow_account_alarms = true
  email_endpoint       = var.alert_email == "" ? null : var.alert_email
}

module "app_secret" {
  count  = var.data_store == "postgres" ? 1 : 0
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/secretsmanager-secret?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  descriptor  = "eks-app"
  description = "Credential of the limited application database user (alternating users, rotated by the rotation stack)"
  kms_key_arn = module.key.key_arn

  recovery_window_in_days = var.secret_recovery_window_days
}

module "cursor_secret" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/secretsmanager-secret?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  descriptor  = "eks-cursor"
  description = "Signing key of the history cursors (JSON key cursor_key); not rotated"
  kms_key_arn = module.key.key_arn

  recovery_window_in_days = var.secret_recovery_window_days
}

# Log group of the application pods (the platform collector writes to it) and the parameter through which it finds it.
resource "aws_cloudwatch_log_group" "pods" {
  name                        = local.pods_log_group_name
  retention_in_days           = var.log_retention_days
  kms_key_id                  = module.key.key_arn
  deletion_protection_enabled = var.log_deletion_protection
}

resource "aws_ssm_parameter" "pods_log_group_name" {
  name        = "/${var.context}-eks/${var.env_type}/security/pods-log-group-name"
  type        = "String"
  tier        = "Standard"
  description = "Name of the log group of the application pods; read by the platform log collector"
  value       = aws_cloudwatch_log_group.pods.name
}
