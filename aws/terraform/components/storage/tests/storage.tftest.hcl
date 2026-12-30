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
}

override_data {
  target = data.aws_ssm_parameter.cluster_name
  values = { insecure_value = "eks-mock" }
}

override_data {
  target = data.aws_ssm_parameter.namespace
  values = { insecure_value = "calculator" }
}

variables {
  context                   = "oecalc"
  region_code               = "useast2"
  env_type                  = "dev"
  cluster_name_parameter    = "/platform/dev/cluster/name"
  namespace_parameter       = "/platform/dev/apps/calculator/namespace"
  permissions_boundary_name = "iamp-useast2-baseline-boundary-org"
  kms_key_arn               = "arn:aws:kms:us-east-2:111122223333:key/00000000-0000-0000-0000-000000000000"
  key_alias                 = "alias/kms-mock"
  alerts_topic_arn          = "arn:aws:sns:us-east-2:111122223333:sns-mock"
  app_secret_arn            = "arn:aws:secretsmanager:us-east-2:111122223333:secret:sm-mock-AbC123"
  force_destroy             = true
  max_receive_count         = 3
  processed_retention_days  = 30
  rejected_retention_days   = 30
  reports_retention_days    = 30
}

run "queues_bucket_and_role" {
  command = apply

  assert {
    condition = (
      module.ingest_queue.queue_name == "sqs-useast2-oecalc-eks-ingest-dev" &&
      module.dead_letter_queue.queue_name == "sqs-useast2-oecalc-eks-ingest-dlq-dev" &&
      module.ingest_queue.effective_settings.visibility_timeout == 300 &&
      module.ingest_queue.effective_settings.retention_seconds == 345600 &&
      module.dead_letter_queue.effective_settings.retention_seconds == 1209600 &&
      module.ingest_queue.effective_settings.receive_wait_seconds == 20 &&
      module.dead_letter_queue.effective_settings.receive_wait_seconds == 20 &&
      module.ingest_queue.effective_settings.kms_key_id == var.kms_key_arn &&
      module.dead_letter_queue.effective_settings.kms_key_id == var.kms_key_arn &&
      module.ingest_queue.effective_settings.redrive_max_count == 3 &&
      module.ingest_queue.effective_settings.redrive_dlq_arn == module.dead_letter_queue.queue_arn
    )
    error_message = "Queue settings must equal storage.yaml."
  }

  assert {
    condition = (
      join(",", module.ingest_queue.effective_settings.policy_sids) == "AllowS3BucketNotifications,DenyInsecureTransport" &&
      join(",", module.dead_letter_queue.effective_settings.policy_sids) == "DenyInsecureTransport" &&
      jsonencode(jsondecode(aws_sqs_queue_redrive_allow_policy.dead_letter.redrive_allow_policy)) == jsonencode({
        redrivePermission = "byQueue", sourceQueueArns = [module.ingest_queue.queue_arn]
      })
    )
    error_message = "S3 may send to the ingestion queue only; the dead-letter queue accepts that queue only."
  }

  assert {
    condition = (
      module.bucket.bucket_name == "bckt-useast2-oecalc-eks-ingest-111122223333-dev" &&
      module.bucket.effective_settings.sse_algorithm == "aws:kms" && module.bucket.effective_settings.versioning == "Enabled" &&
      module.bucket.effective_settings.public_access_block && module.bucket.effective_settings.force_destroy &&
      join(",", module.bucket.effective_settings.policy_sids) == "DenyInsecureTransport,DenyOldTlsVersions" &&
      local.key_alias_arn == "arn:aws:kms:us-east-2:111122223333:alias/kms-mock" &&
      jsonencode(local.bucket_statements[0].condition) == jsonencode({ NumericLessThan = { "s3:TlsVersion" = ["1.2"] } }) &&
      local.bucket_statements[0].effect == "Deny"
    )
    error_message = "Private, versioned bucket with the alias of the key and TLS 1.2 or later."
  }

  assert {
    condition = join(";", [for r in local.lifecycle_rules : join("|", [
      r.id, try(r.prefix, "-"), try(r.expiration_days, "-"), try(r.noncurrent_version_expiration_days, "-"), try(r.abort_incomplete_multipart_upload_days, "-"),
    ])]) == "abort-incomplete-uploads|-|-|-|7;incoming|incoming/|30|7|-;processed|processed/|30|7|-;rejected|rejected/|30|7|-;reports|reports/|30|7|-"
    error_message = "Lifecycle rules must equal the dev bucket of storage.yaml."
  }

  assert {
    condition = length(aws_s3_bucket_notification.ingest.queue) == 1 && alltrue([for q in aws_s3_bucket_notification.ingest.queue : (
      q.queue_arn == module.ingest_queue.queue_arn && join(",", q.events) == "s3:ObjectCreated:*" &&
      q.filter_prefix == "incoming/" && q.filter_suffix == ".csv"
    )])
    error_message = "Only CSV files under incoming/ notify the queue."
  }

  assert {
    condition = (
      module.ingest_identity.effective_settings.role_name == "iamr-useast2-oecalc-eks-ingest-dev" &&
      module.ingest_identity.effective_settings.service_account == "ingest" &&
      join(",", module.ingest_identity.effective_settings.policy_document.Statement[*].Sid) == join(",", [
        "ReadTheApplicationSecret", "PublishToTheAlertsTopic", "UseTheDataKeyThroughSns", "ReceiveFromTheIngestQueue",
        "ReadAndRemoveIncomingFiles", "WriteResultsAndMovedFiles", "ListTheFourPrefixes",
        "UseTheDataKeyThroughSecretsManager", "UseTheDataKeyThroughSqs", "UseTheDataKeyThroughS3",
      ])
    )
    error_message = "The ingest role has the statements of storage.yaml and no other."
  }

  assert {
    condition = (
      module.ingest_identity.effective_settings.policy_document.Statement[3].Resource == module.ingest_queue.queue_arn &&
      module.ingest_identity.effective_settings.policy_document.Statement[4].Resource == "${module.bucket.bucket_arn}/incoming/*" &&
      jsonencode(module.ingest_identity.effective_settings.policy_document.Statement[5].Resource) == jsonencode(
        [for p in ["processed", "rejected", "reports"] : "${module.bucket.bucket_arn}/${p}/*"]
      ) &&
      jsonencode(module.ingest_identity.effective_settings.policy_document.Statement[6].Condition) == jsonencode(
        { StringLike = { "s3:prefix" = ["incoming/*", "processed/*", "rejected/*", "reports/*"] } }
      ) &&
      alltrue([for s in slice(module.ingest_identity.effective_settings.policy_document.Statement, 7, 10) : (
        s.Resource == var.kms_key_arn && s.Condition["ForAnyValue:StringEquals"]["kms:ResourceAliases"] == var.key_alias
      )])
    )
    error_message = "The worker reaches its queue, its four prefixes and the key through the named services only."
  }
}

run "dynamodb_worker" {
  command = apply

  variables {
    data_store        = "dynamodb"
    app_secret_arn    = ""
    history_table_arn = "arn:aws:dynamodb:us-east-2:111122223333:table/tb-useast2-oecalc-eks-history-dev"
    history_key_arn   = "arn:aws:kms:us-east-2:111122223333:key/00000000-0000-0000-0000-000000000001"
    history_key_alias = "alias/kms-useast2-oecalc-eks-history-dev"
  }

  assert {
    condition = (
      module.ingest_queue.effective_settings.visibility_timeout == 900 &&
      join(",", module.ingest_identity.effective_settings.policy_document.Statement[*].Sid) == join(",", [
        "PublishToTheAlertsTopic", "UseTheDataKeyThroughSns", "ReceiveFromTheIngestQueue", "ReadAndRemoveIncomingFiles",
        "WriteResultsAndMovedFiles", "ListTheFourPrefixes", "UseTheDataKeyThroughSqs", "UseTheDataKeyThroughS3",
        "UseTheHistoryTable", "DecryptTheHistoryTableThroughDynamoDb",
      ])
    )
    error_message = "Longer visibility and the history table instead of the database secret."
  }
}
