output "key_arn" {
  description = "ARN of the data key."
  value       = module.key.key_arn
}

output "key_alias" {
  description = "Alias of the data key (role policies use it with kms:ResourceAliases)."
  value       = module.key.alias_name
}

output "alerts_topic_arn" {
  description = "ARN of the alerts topic."
  value       = module.alerts.topic_arn
}

output "app_secret_arn" {
  description = "ARN of the application secret; empty with dynamodb."
  value       = try(module.app_secret[0].secret_arn, "")
}

output "app_secret_name" {
  description = "Name of the application secret; empty with dynamodb."
  value       = try(module.app_secret[0].secret_name, "")
}

output "cursor_secret_arn" {
  description = "ARN of the history cursor key secret."
  value       = module.cursor_secret.secret_arn
}

output "cursor_secret_name" {
  description = "Name of the history cursor key secret."
  value       = module.cursor_secret.secret_name
}

output "pods_log_group_name" {
  description = "Name of the log group of the application pods."
  value       = aws_cloudwatch_log_group.pods.name
}
