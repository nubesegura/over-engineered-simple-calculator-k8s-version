# History table of the DynamoDB store (dev only) and its own customer managed key. Both outlive Destroy DEV: the table
# has deletion protection, the unit is protected against destroy and the key keeps the longest deletion window.
data "aws_region" "current" {}

data "aws_caller_identity" "current" {}

locals {
  # Use of the key: principals of this account, only when the request comes through DynamoDB.
  key_condition = {
    "kms:ViaService"    = ["dynamodb.${data.aws_region.current.region}.amazonaws.com"]
    "kms:CallerAccount" = [data.aws_caller_identity.current.account_id]
  }
  key_statements = [
    {
      sid       = "KeyUsageByAccountPrincipals"
      actions   = ["kms:Encrypt", "kms:Decrypt", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:DescribeKey"]
      condition = { StringEquals = local.key_condition }
    },
    {
      sid       = "KeyGrantsForAwsResources"
      actions   = ["kms:CreateGrant"]
      condition = { StringEquals = local.key_condition, Bool = { "kms:GrantIsForAWSResource" = ["true"] } }
    },
  ]
}

# A table and key that exist outside the state (left by the CloudFormation stack or a destroyed environment) are
# imported, never created again. The alias is created here: it goes away with the stack.
import {
  for_each = toset(var.existing_key_arn == "" ? [] : [var.existing_key_arn])
  to       = module.key.aws_kms_key.this
  id       = element(split("/", each.value), 1)
}

import {
  for_each = toset(var.existing_table_name == "" ? [] : [var.existing_table_name])
  to       = module.table.aws_dynamodb_table.this
  id       = each.value
}

# No service produces data with this key, so custom_statements is needed: without it the block would write a producer
# statement with no principal.
module "key" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/kms-key?ref=v1.0.0"

  context          = var.context
  region_code      = var.region_code
  env_type         = var.env_type
  alias_descriptor = "eks-history"
  name_tag         = true
  description      = "History table key of ${var.context} eks (${var.env_type})"

  deletion_window_days = 30 # the table cannot be read without it
  via_services         = []
  service_producers    = []
  custom_statements    = local.key_statements
}

module "table" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/dynamodb-table?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  descriptor  = "eks-history"

  hash_key    = "pk"
  range_key   = "sk"
  attributes  = [{ name = "pk", type = "S" }, { name = "sk", type = "S" }]
  kms_key_arn = module.key.key_arn

  point_in_time_recovery = true
  deletion_protection    = true
  contributor_insights   = false
  throttle_alarms        = false # unit alarms: the alerts topic is destroyed with dev and the table is not

  depends_on = [module.key] # the alias exists before the table
}
