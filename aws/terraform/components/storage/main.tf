# Ingestion bucket with its event notification to an encrypted queue and dead-letter queue, and the pod identity role of
# the ingest worker. Prefixes of the bucket: incoming/, processed/, rejected/ and reports/.
data "aws_partition" "current" {}

data "aws_region" "current" {}

data "aws_caller_identity" "current" {}

data "aws_ssm_parameter" "cluster_name" {
  name = var.cluster_name_parameter
}

data "aws_ssm_parameter" "namespace" {
  name = var.namespace_parameter
}

locals {
  postgres = var.data_store == "postgres"

  # The bucket names the key by alias, so a replaced key keeps working.
  key_alias_arn = "arn:${data.aws_partition.current.partition}:kms:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:${var.key_alias}"

  lifecycle_rules = concat(
    [
      { id = "abort-incomplete-uploads", abort_incomplete_multipart_upload_days = 7 },
    ],
    [
      for rule in [
        { prefix = "incoming", days = 30 },
        { prefix = "processed", days = var.processed_retention_days },
        { prefix = "rejected", days = var.rejected_retention_days },
        { prefix = "reports", days = var.reports_retention_days },
      ] : { id = rule.prefix, prefix = "${rule.prefix}/", expiration_days = rule.days, noncurrent_version_expiration_days = 7 }
    ],
  )

  # The block already denies requests without TLS.
  bucket_statements = [{
    sid        = "DenyOldTlsVersions"
    effect     = "Deny"
    principals = { AWS = ["*"] }
    actions    = ["s3:*"]
    condition  = { NumericLessThan = { "s3:TlsVersion" = ["1.2"] } }
  }]

  key_conditions = {
    for service in ["secretsmanager", "sns", "sqs", "s3"] : service => {
      "ForAnyValue:StringEquals" = { "kms:ResourceAliases" = [var.key_alias] }
      StringEquals               = { "kms:ViaService" = ["${service}.${data.aws_region.current.region}.amazonaws.com"] }
    }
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

  ingest_statements = concat(
    [for s in [{ sid = "ReadTheApplicationSecret", actions = ["secretsmanager:GetSecretValue"], resources = [var.app_secret_arn] }] : s if local.postgres],
    [
      { sid = "PublishToTheAlertsTopic", actions = ["sns:Publish"], resources = [var.alerts_topic_arn] },
      {
        sid       = "UseTheDataKeyThroughSns"
        actions   = ["kms:GenerateDataKey", "kms:Decrypt"]
        resources = [var.kms_key_arn]
        condition = local.key_conditions["sns"]
      },
      {
        sid = "ReceiveFromTheIngestQueue"
        actions = [
          "sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:ChangeMessageVisibility", "sqs:GetQueueAttributes",
          "sqs:GetQueueUrl",
        ]
        resources = [module.ingest_queue.queue_arn]
      },
      {
        sid       = "ReadAndRemoveIncomingFiles"
        actions   = ["s3:GetObject", "s3:DeleteObject"]
        resources = ["${module.bucket.bucket_arn}/incoming/*"]
      },
      {
        sid       = "WriteResultsAndMovedFiles"
        actions   = ["s3:PutObject"]
        resources = [for prefix in ["processed", "rejected", "reports"] : "${module.bucket.bucket_arn}/${prefix}/*"]
      },
      {
        sid       = "ListTheFourPrefixes"
        actions   = ["s3:ListBucket"]
        resources = [module.bucket.bucket_arn]
        condition = { StringLike = { "s3:prefix" = ["incoming/*", "processed/*", "rejected/*", "reports/*"] } }
      },
    ],
    [for s in [{
      sid       = "UseTheDataKeyThroughSecretsManager"
      actions   = ["kms:Decrypt"]
      resources = [var.kms_key_arn]
      condition = local.key_conditions["secretsmanager"]
    }] : s if local.postgres],
    [
      {
        sid       = "UseTheDataKeyThroughSqs"
        actions   = ["kms:Decrypt"]
        resources = [var.kms_key_arn]
        condition = local.key_conditions["sqs"]
      },
      {
        sid       = "UseTheDataKeyThroughS3"
        actions   = ["kms:GenerateDataKey", "kms:Decrypt"]
        resources = [var.kms_key_arn]
        condition = local.key_conditions["s3"]
      },
    ],
    [for s in [
      { sid = "UseTheHistoryTable", actions = ["dynamodb:PutItem"], resources = [var.history_table_arn] },
      local.decrypt_history,
    ] : s if !local.postgres],
  )
}

module "dead_letter_queue" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/sqs-queue?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  descriptor  = "eks-ingest-dlq"
  kms_key_id  = var.kms_key_arn

  retention_seconds    = 1209600 # 14 days, the maximum, to give the owner time to look at it
  receive_wait_seconds = 20
}

module "ingest_queue" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/sqs-queue?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  descriptor  = "eks-ingest"
  kms_key_id  = var.kms_key_arn

  # The worker validates a file row by row before it deletes the message; with the history table it takes longer.
  visibility_timeout   = local.postgres ? 300 : 900
  retention_seconds    = 345600
  receive_wait_seconds = 20
  redrive              = { dlq_arn = module.dead_letter_queue.queue_arn, max_receive_count = var.max_receive_count }
  allow_bucket_arns    = [module.bucket.bucket_arn]
}

resource "aws_sqs_queue_redrive_allow_policy" "dead_letter" {
  queue_url = module.dead_letter_queue.queue_url

  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [module.ingest_queue.queue_arn]
  })
}

module "bucket" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/s3-bucket?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  descriptor  = "eks-ingest"

  kms_key_arn       = local.key_alias_arn
  force_destroy     = var.force_destroy
  lifecycle_rules   = local.lifecycle_rules
  policy_statements = local.bucket_statements
}

resource "aws_s3_bucket_notification" "ingest" {
  bucket = module.bucket.bucket_name

  queue {
    queue_arn     = module.ingest_queue.queue_arn
    events        = ["s3:ObjectCreated:*"]
    filter_prefix = "incoming/"
    filter_suffix = ".csv"
  }

  # S3 checks that it may send to the queue when the notification is created, so the queue policy comes first.
  depends_on = [module.ingest_queue]
}

module "ingest_identity" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/eks-pod-identity?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  descriptor  = "eks-ingest"

  cluster_name              = data.aws_ssm_parameter.cluster_name.insecure_value
  namespace                 = data.aws_ssm_parameter.namespace.insecure_value
  service_account           = "ingest"
  permissions_boundary_name = var.permissions_boundary_name
  statements                = local.ingest_statements
}
