# Alternating-user rotation function of the application secret, its errors alarm and the schedule. Applied after the
# migration has created the database user. The master secret is rotated by RDS (unit database). Terraform never reads or
# manages a value of a secret.
data "aws_region" "current" {}

data "aws_caller_identity" "current" {}

data "aws_ssm_parameter" "private_subnet_ids" {
  name = var.private_subnet_ids_parameter
}

locals {
  # Two subnets, one per zone, as the CloudFormation templates take them.
  subnet_ids = slice(split(",", data.aws_ssm_parameter.private_subnet_ids.insecure_value), 0, 2)

  # Only these four: the block adds WriteOwnLogs and VpcNetworkInterfaces itself, and a repeated sid is refused by IAM.
  statements = [
    {
      sid = "RotateTheApplicationSecret"
      actions = [
        "secretsmanager:DescribeSecret", "secretsmanager:GetSecretValue", "secretsmanager:PutSecretValue",
        "secretsmanager:UpdateSecretVersionStage",
      ]
      resources = [var.app_secret_arn]
    },
    { sid = "ReadTheMasterSecret", actions = ["secretsmanager:GetSecretValue"], resources = [var.master_secret_arn] },
    # GetRandomPassword does not support resource-level permissions.
    { sid = "GenerateRandomPassword", actions = ["secretsmanager:GetRandomPassword"], resources = ["*"] },
    {
      sid       = "UseTheDataKeyThroughSecretsManager"
      actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
      resources = [var.kms_key_arn]
      condition = {
        "ForAnyValue:StringEquals" = { "kms:ResourceAliases" = [var.key_alias] }
        StringEquals               = { "kms:ViaService" = ["secretsmanager.${data.aws_region.current.region}.amazonaws.com"] }
      }
    },
  ]
}

module "function" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/lambda-function?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  service     = "eks-db-rotation"

  runtime      = "python3.14"
  architecture = "arm64"
  handler      = "app.lambda_handler"
  memory_mb    = 256
  timeout_s    = 60
  artifact     = var.artifact
  create_alias = false
  tracing      = false

  log_retention_days        = var.log_retention_days
  log_group_kms_key_arn     = var.kms_key_arn
  permissions_boundary_name = var.permissions_boundary_name
  trust_source_account      = true
  vpc                       = { subnet_ids = local.subnet_ids, security_group_ids = [var.security_group_id] }
  statements                = local.statements

  environment = {
    # The instance, not the proxy: the rotation changes the user on the database itself.
    DB_HOST           = var.database_address
    DB_PORT           = tostring(var.database_port)
    DB_NAME           = var.database_name
    MASTER_SECRET_ARN = var.master_secret_arn
    SSL_ROOT_CERT     = "/var/task/rds-global-bundle.pem"
    LOG_LEVEL         = "INFO"
  }

  alarm_topic_arn = var.alerts_topic_arn
  alarms = {
    errors = {
      period              = 300
      threshold           = 1
      comparison_operator = "GreaterThanOrEqualToThreshold"
      description         = "The database rotation function failed: the application credential may not have rotated"
    }
  }
}

# Only Secrets Manager, only from this account, and only for the application secret.
resource "aws_lambda_permission" "secrets_manager" {
  action         = "lambda:InvokeFunction"
  function_name  = module.function.function_name
  principal      = "secretsmanager.amazonaws.com"
  source_account = data.aws_caller_identity.current.account_id
  source_arn     = var.app_secret_arn
}

resource "aws_secretsmanager_secret_rotation" "app" {
  secret_id           = var.app_secret_arn
  rotation_lambda_arn = module.function.function_arn
  rotate_immediately  = false

  # Days fixed in the expression: gaps of 3 days (4 at the end of months of 31 days).
  rotation_rules {
    schedule_expression = "cron(0 ${var.rotation_window_start_hour_utc} 1,4,7,10,13,16,19,22,25,28 * ? *)"
    duration            = var.rotation_window_duration
  }

  depends_on = [aws_lambda_permission.secrets_manager]
}
