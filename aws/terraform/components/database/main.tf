# PostgreSQL instance with the master secret managed by RDS, and the RDS Proxy the pods connect to. The instance is
# registered in the proxy by the unit proxytarget, after the migration has created the application user.
data "aws_partition" "current" {}

data "aws_region" "current" {}

data "aws_caller_identity" "current" {}

data "aws_ssm_parameter" "private_subnet_ids" {
  name = var.private_subnet_ids_parameter
}

locals {
  # Two subnets, one per zone, as the CloudFormation templates take them.
  subnet_ids = slice(split(",", data.aws_ssm_parameter.private_subnet_ids.insecure_value), 0, 2)
  suffix     = "${var.region_code}-${var.context}-eks-${var.env_type}"
  proxy_name = "rdsp-${local.suffix}"
  role_name  = "iamr-${var.region_code}-${var.context}-eks-proxy-${var.env_type}"

  boundary_policy_arn = "arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}:policy/${var.permissions_boundary_name}"
}

module "instance" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/rds-postgres?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  descriptor  = "eks"

  subnet_ids         = local.subnet_ids
  security_group_ids = [var.database_security_group_id]
  kms_key_arn        = var.kms_key_arn

  engine_major_version = "17"
  instance_class       = var.instance_class
  allocated_storage    = var.allocated_storage
  port                 = var.database_port
  db_name              = var.db_name
  master_username      = "calcadmin"
  master_rotation_days = 3

  multi_az                 = var.multi_az
  backup_retention_days    = var.backup_retention_days
  deletion_protection      = var.deletion_protection
  skip_final_snapshot      = var.skip_final_snapshot
  delete_automated_backups = var.delete_automated_backups
  apply_immediately        = var.apply_immediately
  export_engine_logs       = var.export_engine_logs
  log_retention_days       = var.log_retention_days
}

# Every secret refuses non-TLS access. The two application secrets get this from their block.
resource "aws_secretsmanager_secret_policy" "master" {
  secret_arn          = module.instance.master_secret_arn
  block_public_policy = true

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "DenyInsecureTransport"
      Effect    = "Deny"
      Principal = "*"
      Action    = "secretsmanager:*"
      Resource  = "*"
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
}

# Proxy role: the application secret only; the key is used through Secrets Manager only and by alias.
resource "aws_iam_role" "proxy" {
  name                 = local.role_name
  permissions_boundary = local.boundary_policy_arn

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "rds.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = { StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.current.account_id } }
    }]
  })
}

resource "aws_iam_role_policy" "proxy" {
  name = "iamp-${var.region_code}-${var.context}-eks-proxy-${var.env_type}"
  role = aws_iam_role.proxy.name

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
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
          StringEquals               = { "kms:ViaService" = "secretsmanager.${data.aws_region.current.region}.amazonaws.com" }
        }
      },
    ]
  })
}

# Created before the proxy, so RDS finds it with retention and the data key.
resource "aws_cloudwatch_log_group" "proxy" {
  name              = "/aws/rds/proxy/${local.proxy_name}"
  retention_in_days = var.log_retention_days
  kms_key_id        = var.kms_key_arn
}

resource "aws_db_proxy" "this" {
  name                   = local.proxy_name
  engine_family          = "POSTGRESQL"
  require_tls            = true
  idle_client_timeout    = 1800
  debug_logging          = false
  role_arn               = aws_iam_role.proxy.arn
  vpc_subnet_ids         = local.subnet_ids
  vpc_security_group_ids = [var.proxy_security_group_id]

  auth {
    auth_scheme               = "SECRETS"
    secret_arn                = var.app_secret_arn
    iam_auth                  = "DISABLED" # team rule: no IAM database authentication
    client_password_auth_type = "POSTGRES_SCRAM_SHA_256"
    description               = "Limited application user"
  }

  depends_on = [aws_iam_role_policy.proxy, aws_cloudwatch_log_group.proxy]
}
