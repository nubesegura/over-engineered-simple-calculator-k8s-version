output "table_name" {
  description = "Name of the history table (chart values and alarms)."
  value       = module.table.table_name
}

output "table_arn" {
  description = "ARN of the history table."
  value       = module.table.table_arn
}

output "key_arn" {
  description = "ARN of the key of the history table."
  value       = module.key.key_arn
}

output "key_alias" {
  description = "Alias of the key of the history table (role policies use it with kms:ResourceAliases)."
  value       = module.key.alias_name
}
