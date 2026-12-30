# Offline: the provider is mocked, nothing is created.
mock_provider "google" {
  source = "../contracts/mocks"
}

variables {
  context             = "oecalc"
  part                = "gke"
  region_code         = "uscentral1"
  region              = "us-central1"
  env_type            = "dev"
  project_number      = "123456789012"
  contract_bucket     = "bckt-mock"
  data_key_id         = "projects/mock/locations/us-central1/keyRings/mock/cryptoKeys/data"
  deletion_protection = false
  retention_days      = { incoming = 30, processed = 30, rejected = 30, reports = 30 }
}

run "only_new_files_of_incoming_notify" {
  command = plan

  assert {
    condition     = output.bucket_name == "bckt-uscentral1-oecalc-gke-ingest-123456789012-dev"
    error_message = "The name must match the pattern of the platform."
  }

  assert {
    condition = (
      google_storage_notification.incoming.object_name_prefix == "incoming/" &&
      google_storage_notification.incoming.event_types == toset(["OBJECT_FINALIZE"])
    )
    error_message = "The files that the worker writes must not start it again."
  }
}

run "failed_messages" {
  command = plan

  assert {
    condition = (
      google_pubsub_subscription.ingest.name == "sub-uscentral1-oecalc-gke-ingest-dev" &&
      google_pubsub_subscription.ingest.dead_letter_policy[0].max_delivery_attempts == 5 &&
      google_pubsub_subscription.ingest.retry_policy[0].minimum_backoff == "60s" &&
      google_pubsub_subscription.ingest.ack_deadline_seconds == 600
    )
    error_message = "5 attempts with a wait between them."
  }

  assert {
    condition = (
      google_pubsub_subscription.dead_letter.name == "sub-uscentral1-oecalc-gke-ingest-dlq-dev" &&
      google_pubsub_subscription.dead_letter.message_retention_duration == "1209600s" &&
      google_pubsub_topic.dead_letter.name == "ps-uscentral1-oecalc-gke-ingest-dlq-dev"
    )
    error_message = "The dead-letter topic needs a subscription, or its messages are lost."
  }

  assert {
    condition     = google_pubsub_subscription.ingest.expiration_policy[0].ttl == "" && google_pubsub_subscription.dead_letter.expiration_policy[0].ttl == ""
    error_message = "A subscription without traffic must not expire."
  }
}

run "fewer_attempts_are_rejected" {
  command = plan

  variables {
    max_delivery_attempts = 3
  }

  expect_failures = [var.max_delivery_attempts]
}

run "rights" {
  command = plan

  assert {
    condition = (
      local.worker == "serviceAccount:ingest@example.com" &&
      google_pubsub_subscription_iam_member.worker.role == "roles/pubsub.subscriber" &&
      google_pubsub_subscription_iam_member.worker.member == local.worker
    )
    error_message = "The worker reads its subscription and nothing else of the queue."
  }

  assert {
    condition = (
      google_pubsub_topic_iam_member.storage.role == "roles/pubsub.publisher" &&
      google_pubsub_topic_iam_member.storage.member == "serviceAccount:storage-agent@example.com" &&
      google_pubsub_topic_iam_member.dead_letter.role == "roles/pubsub.publisher" &&
      google_pubsub_topic_iam_member.dead_letter.member == local.pubsub_agent &&
      google_pubsub_subscription_iam_member.dead_letter.role == "roles/pubsub.subscriber" &&
      google_pubsub_subscription_iam_member.dead_letter.member == local.pubsub_agent
    )
    error_message = "Cloud Storage publishes the events and Pub/Sub moves the failed messages."
  }

  assert {
    condition = join(" ", [for name, grant in local.bucket_grants : "${name}=${grant.role}:${grant.object_prefix}"]) == join(" ", [
      "incoming=roles/storage.objectUser:incoming/",
      "list=roles/storage.legacyBucketReader:*",
      "processed=roles/storage.objectUser:processed/",
      "rejected=roles/storage.objectUser:rejected/",
      "reports=roles/storage.objectUser:reports/",
    ])
    error_message = "The worker writes only in the four folders; on the whole bucket it only lists."
  }
}
