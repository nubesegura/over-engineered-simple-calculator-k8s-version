module "contracts" {
  source = "../contracts"

  bucket   = var.contract_bucket
  env_type = var.env_type
  context  = var.context
}

# Account that Cloud Storage uses to publish the events; the baseline created it
data "google_storage_project_service_account" "this" {}

locals {
  name          = "${var.region_code}-${var.context}-${var.part}-ingest"
  worker        = "serviceAccount:${module.contracts.service_accounts["sa-${var.context}-${var.part}-ingest"]}"
  storage_agent = "serviceAccount:${data.google_storage_project_service_account.this.email_address}"
  pubsub_agent  = "serviceAccount:service-${var.project_number}@gcp-sa-pubsub.iam.gserviceaccount.com"
  folders       = keys(var.retention_days)

  # Rights of the worker, by folder; "*" is the whole bucket
  bucket_grants = merge(
    # A retry writes the same file again, and replacing an object needs the right to delete it. No predefined role is
    # narrower and has both.
    { for folder in local.folders : folder => { role = "roles/storage.objectUser", object_prefix = "${folder}/" } },
    # Without the right to list, a file that is already gone answers "forbidden" instead of "not found", and the worker
    # would retry it. It shows names, not content.
    { list = { role = "roles/storage.legacyBucketReader", object_prefix = "*" } },
  )
}

# Shared block, pinned to a release tag.
module "bucket" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/gcp/storage-bucket?ref=v1.0.0"

  context        = var.context
  region_code    = var.region_code
  env_type       = var.env_type
  descriptor     = "${var.part}-ingest"
  project_number = var.project_number
  location       = var.region
  kms_key_id     = var.data_key_id

  deletion_protection                = var.deletion_protection
  force_destroy                      = !var.deletion_protection
  soft_delete_days                   = 7
  noncurrent_version_expiration_days = 7
  object_expirations                 = [for folder in local.folders : { days = var.retention_days[folder], prefixes = ["${folder}/"] }]

  iam_members = { for name, grant in local.bucket_grants : name => {
    role          = grant.role
    member        = local.worker
    object_prefix = grant.object_prefix == "*" ? null : grant.object_prefix
  } }
}

resource "google_pubsub_topic" "ingest" {
  name = "ps-${local.name}-${var.env_type}"
}

resource "google_pubsub_topic" "dead_letter" {
  name = "ps-${local.name}-dlq-${var.env_type}"
}

resource "google_pubsub_topic_iam_member" "storage" {
  topic  = google_pubsub_topic.ingest.id
  role   = "roles/pubsub.publisher"
  member = local.storage_agent
}

# The worker only reads the attributes, so the message has no body.
resource "google_storage_notification" "incoming" {
  bucket             = module.bucket.bucket_name
  topic              = google_pubsub_topic.ingest.id
  payload_format     = "NONE"
  event_types        = ["OBJECT_FINALIZE"]
  object_name_prefix = "incoming/"

  # Cloud Storage checks that it can publish when the notification is created, and an event without a subscription is lost
  depends_on = [google_pubsub_topic_iam_member.storage, google_pubsub_subscription.ingest]
}

resource "google_pubsub_subscription" "ingest" {
  name                       = "sub-${local.name}-${var.env_type}"
  topic                      = google_pubsub_topic.ingest.id
  ack_deadline_seconds       = 600
  message_retention_duration = "345600s"

  # The worker returns a failed message at once: without a wait, the attempts would end in seconds
  retry_policy {
    minimum_backoff = "60s"
    maximum_backoff = "600s"
  }

  dead_letter_policy {
    dead_letter_topic     = google_pubsub_topic.dead_letter.id
    max_delivery_attempts = var.max_delivery_attempts
  }

  expiration_policy {
    ttl = "" # never, even without traffic
  }

  depends_on = [google_pubsub_subscription.dead_letter]
}

# A topic without a subscription loses its messages. 14 days give time to look at them.
resource "google_pubsub_subscription" "dead_letter" {
  name                       = "sub-${local.name}-dlq-${var.env_type}"
  topic                      = google_pubsub_topic.dead_letter.id
  message_retention_duration = "1209600s"

  expiration_policy {
    ttl = ""
  }
}

resource "google_pubsub_subscription_iam_member" "worker" {
  subscription = google_pubsub_subscription.ingest.name
  role         = "roles/pubsub.subscriber"
  member       = local.worker
}

# Pub/Sub itself moves a failed message: it publishes the copy and acknowledges the original
resource "google_pubsub_topic_iam_member" "dead_letter" {
  topic  = google_pubsub_topic.dead_letter.id
  role   = "roles/pubsub.publisher"
  member = local.pubsub_agent
}

resource "google_pubsub_subscription_iam_member" "dead_letter" {
  subscription = google_pubsub_subscription.ingest.name
  role         = "roles/pubsub.subscriber"
  member       = local.pubsub_agent
}
