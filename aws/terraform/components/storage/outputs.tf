output "ingest_queue_url" {
  description = "URL of the ingestion queue."
  value       = module.ingest_queue.queue_url
}

output "ingest_bucket_name" {
  description = "Name of the ingestion bucket."
  value       = module.bucket.bucket_name
}

output "ingest_queue_name" {
  description = "Name of the ingestion queue (alarms)."
  value       = module.ingest_queue.queue_name
}

output "dead_letter_queue_name" {
  description = "Name of the dead-letter queue (alarms)."
  value       = module.dead_letter_queue.queue_name
}
