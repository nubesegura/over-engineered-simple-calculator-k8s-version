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
  mock_data "aws_ssm_parameter" {
    defaults = { insecure_value = "subnet-00000000000000000,subnet-11111111111111111,subnet-22222222222222222" }
  }
  mock_resource "aws_db_instance" {
    defaults = {
      master_user_secret = [{
        kms_key_id    = "arn:aws:kms:us-east-2:111122223333:key/00000000-0000-0000-0000-000000000000"
        secret_arn    = "arn:aws:secretsmanager:us-east-2:111122223333:secret:rds!db-00000000-0000-0000-0000-000000000000-AbC123"
        secret_status = "active"
      }]
    }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::111122223333:role/iamr-mock" }
  }
}

variables {
  context                      = "oecalc"
  region_code                  = "useast2"
  env_type                     = "dev"
  private_subnet_ids_parameter = "/platform/dev/network/private-subnet-ids"
  permissions_boundary_name    = "iamp-useast2-baseline-boundary-org"
  database_security_group_id   = "sg-00000000000000000"
  proxy_security_group_id      = "sg-11111111111111111"
  kms_key_arn                  = "arn:aws:kms:us-east-2:111122223333:key/00000000-0000-0000-0000-000000000000"
  key_alias                    = "alias/kms-useast2-oecalc-eks-dev"
  app_secret_arn               = "arn:aws:secretsmanager:us-east-2:111122223333:secret:sm-mock-AbC123"
  instance_class               = "db.t4g.micro"
  allocated_storage            = 20
  db_name                      = "calculator"
  database_port                = 5432
  multi_az                     = false
  backup_retention_days        = 1
  deletion_protection          = false
  skip_final_snapshot          = true
  delete_automated_backups     = true
  apply_immediately            = true
  export_engine_logs           = false
  log_retention_days           = 14
}

run "instance_and_proxy" {
  command = apply

  assert {
    condition     = output.identifier == "rds-useast2-oecalc-eks-dev" && output.db_name == "calculator" && output.proxy_name == "rdsp-useast2-oecalc-eks-dev"
    error_message = "Names must equal database.yaml."
  }

  assert {
    condition = (
      aws_db_proxy.this.require_tls && !aws_db_proxy.this.debug_logging && aws_db_proxy.this.engine_family == "POSTGRESQL" &&
      aws_db_proxy.this.idle_client_timeout == 1800 && aws_db_proxy.this.role_arn == aws_iam_role.proxy.arn &&
      join(",", sort(aws_db_proxy.this.vpc_subnet_ids)) == "subnet-00000000000000000,subnet-11111111111111111" &&
      join(",", aws_db_proxy.this.vpc_security_group_ids) == var.proxy_security_group_id
    )
    error_message = "The proxy requires TLS and sits in the two private subnets with its own group."
  }

  assert {
    condition = length(aws_db_proxy.this.auth) == 1 && alltrue([for a in aws_db_proxy.this.auth : (
      a.auth_scheme == "SECRETS" && a.iam_auth == "DISABLED" && a.client_password_auth_type == "POSTGRES_SCRAM_SHA_256" &&
      a.secret_arn == var.app_secret_arn
    )])
    error_message = "Only the application secret, by password, without IAM authentication."
  }

  assert {
    condition = (
      aws_iam_role.proxy.name == "iamr-useast2-oecalc-eks-proxy-dev" &&
      aws_iam_role.proxy.permissions_boundary == "arn:aws:iam::111122223333:policy/iamp-useast2-baseline-boundary-org" &&
      jsonencode(jsondecode(aws_iam_role.proxy.assume_role_policy).Statement) == jsonencode([{
        Effect    = "Allow"
        Principal = { Service = "rds.amazonaws.com" }
        Action    = "sts:AssumeRole"
        Condition = { StringEquals = { "aws:SourceAccount" = "111122223333" } }
      }])
    )
    error_message = "Proxy role: boundary and trust of this account only."
  }

  assert {
    condition = jsonencode(jsondecode(aws_iam_role_policy.proxy.policy).Statement) == jsonencode([
      {
        Sid      = "ReadTheApplicationSecret"
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
        Resource = var.app_secret_arn
      },
      {
        Sid      = "DecryptTheSecretWithTheDataKey"
        Effect   = "Allow"
        Action   = "kms:Decrypt"
        Resource = var.kms_key_arn
        Condition = {
          "ForAnyValue:StringEquals" = { "kms:ResourceAliases" = [var.key_alias] }
          StringEquals               = { "kms:ViaService" = "secretsmanager.us-east-2.amazonaws.com" }
        }
      },
    ])
    error_message = "Proxy role policy must equal database.yaml."
  }

  assert {
    condition = (
      aws_secretsmanager_secret_policy.master.secret_arn == output.master_secret_arn &&
      aws_secretsmanager_secret_policy.master.block_public_policy &&
      jsonencode(jsondecode(aws_secretsmanager_secret_policy.master.policy).Statement) == jsonencode([{
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = "secretsmanager:*"
        Resource  = "*"
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      }])
    )
    error_message = "The master secret refuses non-TLS access."
  }

  assert {
    condition = (
      aws_cloudwatch_log_group.proxy.name == "/aws/rds/proxy/rdsp-useast2-oecalc-eks-dev" &&
      aws_cloudwatch_log_group.proxy.retention_in_days == 14 && aws_cloudwatch_log_group.proxy.kms_key_id == var.kms_key_arn
    )
    error_message = "Proxy log group with retention and the data key."
  }
}
