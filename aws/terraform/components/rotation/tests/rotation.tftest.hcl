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
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::111122223333:role/iamr-mock" }
  }
  mock_resource "aws_lambda_function" {
    defaults = { arn = "arn:aws:lambda:us-east-2:111122223333:function:fnc-mock" }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = { arn = "arn:aws:logs:us-east-2:111122223333:log-group:mock" }
  }
  mock_data "aws_ssm_parameter" {
    defaults = { insecure_value = "subnet-0000000000000000a,subnet-0000000000000000b,subnet-0000000000000000c" }
  }
}

variables {
  context                        = "oecalc"
  region_code                    = "useast2"
  env_type                       = "dev"
  private_subnet_ids_parameter   = "/platform/dev/network/private-subnet-ids"
  permissions_boundary_name      = "iamp-useast2-baseline-boundary-org"
  security_group_id              = "sg-00000000000000000"
  kms_key_arn                    = "arn:aws:kms:us-east-2:111122223333:key/00000000-0000-0000-0000-000000000000"
  key_alias                      = "alias/kms-mock"
  alerts_topic_arn               = "arn:aws:sns:us-east-2:111122223333:sns-mock"
  app_secret_arn                 = "arn:aws:secretsmanager:us-east-2:111122223333:secret:sm-mock-AbC123"
  master_secret_arn              = "arn:aws:secretsmanager:us-east-2:111122223333:secret:sm-adm-AbC123"
  database_address               = "mock.example.invalid"
  database_port                  = 5432
  database_name                  = "calculator"
  rotation_window_start_hour_utc = 14
  rotation_window_duration       = "8h"
  log_retention_days             = 14
  artifact = {
    bucket     = "artifacts-mock"
    key        = "rotation/mock.zip"
    sha256_b64 = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
  }
}

run "function_permission_and_schedule" {
  command = apply

  assert {
    condition = (
      module.function.function_name == "fnc-useast2-oecalc-eks-db-rotation-dev" &&
      module.function.effective_settings.runtime == "python3.14" &&
      join(",", module.function.effective_settings.architectures) == "arm64" &&
      module.function.effective_settings.memory_size == 256 && module.function.effective_settings.timeout == 60 &&
      module.function.effective_settings.handler == "app.lambda_handler" && module.function.effective_settings.alias_name == null &&
      module.function.effective_settings.log_group_retention == 14 &&
      module.function.effective_settings.log_group_kms_key_id == var.kms_key_arn &&
      module.function.effective_settings.environment.DB_HOST == var.database_address &&
      module.function.effective_settings.environment.MASTER_SECRET_ARN == var.master_secret_arn &&
      join(",", local.subnet_ids) == "subnet-0000000000000000a,subnet-0000000000000000b"
    )
    error_message = "Function settings must equal rotation.yaml."
  }

  assert {
    condition = (
      length(distinct(module.function.effective_settings.policy_document.Statement[*].Sid)) == length(module.function.effective_settings.policy_document.Statement) &&
      join(",", sort(module.function.effective_settings.policy_document.Statement[*].Sid)) == join(",", [
        "GenerateRandomPassword", "ReadTheMasterSecret", "RotateTheApplicationSecret",
        "UseTheDataKeyThroughSecretsManager", "VpcNetworkInterfaces", "WriteOwnLogs",
      ])
    )
    error_message = "The final policy has unique sids: the four of this unit and the two of the block."
  }

  # Statements 1 to 4 are the ones of this unit; the block puts WriteOwnLogs before them and the network one after.
  assert {
    condition = jsonencode(slice(module.function.effective_settings.policy_document.Statement, 1, 5)) == jsonencode([
      {
        Sid    = "RotateTheApplicationSecret"
        Effect = "Allow"
        Action = [
          "secretsmanager:DescribeSecret", "secretsmanager:GetSecretValue", "secretsmanager:PutSecretValue",
          "secretsmanager:UpdateSecretVersionStage",
        ]
        Resource = var.app_secret_arn
      },
      { Sid = "ReadTheMasterSecret", Effect = "Allow", Action = "secretsmanager:GetSecretValue", Resource = var.master_secret_arn },
      { Sid = "GenerateRandomPassword", Effect = "Allow", Action = "secretsmanager:GetRandomPassword", Resource = "*" },
      {
        Sid = "UseTheDataKeyThroughSecretsManager", Effect = "Allow", Action = ["kms:Decrypt", "kms:GenerateDataKey"], Resource = var.kms_key_arn
        Condition = {
          "ForAnyValue:StringEquals" = { "kms:ResourceAliases" = var.key_alias }
          StringEquals               = { "kms:ViaService" = "secretsmanager.us-east-2.amazonaws.com" }
        }
      },
    ])
    error_message = "Rotation role statements must equal rotation.yaml."
  }

  assert {
    condition     = module.function.effective_settings.role_boundary == "arn:aws:iam::111122223333:policy/iamp-useast2-baseline-boundary-org"
    error_message = "The rotation role carries the baseline boundary."
  }

  assert {
    condition = (
      join(",", keys(module.function.effective_settings.alarms)) == "errors" &&
      module.function.effective_settings.alarms.errors.period == 300 && module.function.effective_settings.alarms.errors.threshold == 1
    )
    error_message = "One errors alarm, no throttles alarm."
  }

  assert {
    condition = (
      aws_lambda_permission.secrets_manager.principal == "secretsmanager.amazonaws.com" &&
      aws_lambda_permission.secrets_manager.source_account == "111122223333" &&
      aws_lambda_permission.secrets_manager.source_arn == var.app_secret_arn
    )
    error_message = "Only Secrets Manager, for this account and the application secret, invokes the function."
  }

  assert {
    condition = (
      aws_secretsmanager_secret_rotation.app.secret_id == var.app_secret_arn &&
      !aws_secretsmanager_secret_rotation.app.rotate_immediately &&
      alltrue([for r in aws_secretsmanager_secret_rotation.app.rotation_rules : (
        r.schedule_expression == "cron(0 14 1,4,7,10,13,16,19,22,25,28 * ? *)" && r.duration == "8h"
      )])
    )
    error_message = "The schedule of rotation.yaml, without an immediate rotation."
  }
}
