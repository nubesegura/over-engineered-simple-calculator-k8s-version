# One pod identity role per workload (calc = add, subtract, multiply and divide; history; migrate). Each one reads only
# secrets of this application and uses only its data key, by ARN, alias and service. The ingest role belongs to the unit
# storage; the node role is the platform's and gets no application permission. With dynamodb there are no database
# secrets and no migrate role, and each role gets its one action on the history table.
data "aws_region" "current" {}

data "aws_ssm_parameter" "cluster_name" {
  name = var.cluster_name_parameter
}

data "aws_ssm_parameter" "namespace" {
  name = var.namespace_parameter
}

locals {
  postgres = var.data_store == "postgres"

  # The key, only for this alias and only when the request comes through the named service.
  key_conditions = {
    for service in ["secretsmanager", "sns"] : service => {
      "ForAnyValue:StringEquals" = { "kms:ResourceAliases" = [var.key_alias] }
      StringEquals               = { "kms:ViaService" = ["${service}.${data.aws_region.current.region}.amazonaws.com"] }
    }
  }

  read_app_secret = { sid = "ReadTheApplicationSecret", actions = ["secretsmanager:GetSecretValue"], resources = [var.app_secret_arn] }
  decrypt_secret = {
    sid       = "DecryptTheSecretThroughSecretsManager"
    actions   = ["kms:Decrypt"]
    resources = [var.kms_key_arn]
    condition = local.key_conditions["secretsmanager"]
  }
  publish_alerts = { sid = "PublishToTheAlertsTopic", actions = ["sns:Publish"], resources = [var.alerts_topic_arn] }
  use_key_for_sns = {
    sid       = "UseTheDataKeyThroughSns"
    actions   = ["kms:GenerateDataKey", "kms:Decrypt"]
    resources = [var.kms_key_arn]
    condition = local.key_conditions["sns"]
  }

  decrypt_history = {
    sid       = "DecryptTheHistoryTableThroughDynamoDb"
    actions   = ["kms:Decrypt"]
    resources = [var.history_key_arn]
    condition = {
      "ForAnyValue:StringEquals" = { "kms:ResourceAliases" = [var.history_key_alias] }
      StringEquals               = { "kms:ViaService" = ["dynamodb.${data.aws_region.current.region}.amazonaws.com"] }
    }
  }

  # The key of each entry is also the name of the Kubernetes service account, which the chart must use exactly.
  workloads = merge(
    {
      calc = concat(
        [for s in [local.read_app_secret, local.decrypt_secret] : s if local.postgres],
        [local.publish_alerts, local.use_key_for_sns],
        [for s in [
          { sid = "UseTheHistoryTable", actions = ["dynamodb:PutItem"], resources = [var.history_table_arn] },
          local.decrypt_history,
        ] : s if !local.postgres],
      )
      history = concat(
        [for s in [local.read_app_secret] : s if local.postgres],
        [
          { sid = "ReadTheCursorSecret", actions = ["secretsmanager:GetSecretValue"], resources = [var.cursor_secret_arn] },
          local.decrypt_secret,
          local.publish_alerts,
          local.use_key_for_sns,
        ],
        [for s in [
          { sid = "UseTheHistoryTable", actions = ["dynamodb:Query"], resources = [var.history_table_arn] },
          local.decrypt_history,
        ] : s if !local.postgres],
      )
    },
    { for name in ["migrate"] : name => [
      { sid = "ReadTheMasterSecret", actions = ["secretsmanager:GetSecretValue"], resources = [var.master_secret_arn] },
      local.read_app_secret,
      local.decrypt_secret,
    ] if local.postgres },
  )
}

module "workload" {
  source   = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/eks-pod-identity?ref=v1.0.0"
  for_each = local.workloads

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  descriptor  = "eks-${each.key}"

  cluster_name              = data.aws_ssm_parameter.cluster_name.insecure_value
  namespace                 = data.aws_ssm_parameter.namespace.insecure_value
  service_account           = each.key
  permissions_boundary_name = var.permissions_boundary_name
  statements                = each.value
}
