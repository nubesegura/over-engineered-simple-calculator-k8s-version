# Customer managed key of the application, encrypted alerts topic and the two application secrets. The secrets have no
# value here: the pipeline writes the first one once, and Terraform never reads or manages it.
data "aws_partition" "current" {}

data "aws_region" "current" {}

data "aws_caller_identity" "current" {}

locals {
  log_group_prefix = "arn:${data.aws_partition.current.partition}:logs:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:log-group:"

  # The only log groups the Logs service may encrypt with the key (units database and rotation), by exact name.
  key_log_group_arns = [
    "${local.log_group_prefix}/aws/rds/proxy/rdsp-${var.region_code}-${var.context}-eks-${var.env_type}",
    "${local.log_group_prefix}/aws/lambda/fnc-${var.region_code}-${var.context}-eks-db-rotation-${var.env_type}",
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
