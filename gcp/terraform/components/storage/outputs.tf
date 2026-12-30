output "bucket_name" {
  description = "Name of the ingestion bucket. It waits for the notification."
  value       = module.bucket.bucket_name

  depends_on = [google_storage_notification.incoming]
}

output "subscription_name" {
  description = "Name of the subscription of the worker. It waits for its rights."
  value       = google_pubsub_subscription.ingest.name

  depends_on = [
    google_pubsub_subscription_iam_member.worker,
    google_pubsub_subscription_iam_member.dead_letter,
    google_pubsub_topic_iam_member.dead_letter,
  ]
}

output "dead_letter_subscription_name" {
  description = "Name of the subscription that keeps the failed messages."
  value       = google_pubsub_subscription.dead_letter.name
}
