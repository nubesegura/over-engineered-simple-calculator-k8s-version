output "calc_role_arn" {
  description = "Role of the four operation services."
  value       = module.workload["calc"].role_arn
}

output "history_role_arn" {
  description = "Role of the history service."
  value       = module.workload["history"].role_arn
}

output "migrate_role_arn" {
  description = "Role of the migration job; empty with dynamodb."
  value       = try(module.workload["migrate"].role_arn, "")
}
