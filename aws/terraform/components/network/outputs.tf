output "database_security_group_id" {
  description = "Database security group id."
  value       = module.database.security_group_id
}

output "proxy_security_group_id" {
  description = "RDS Proxy security group id."
  value       = module.proxy.security_group_id
}

output "rotation_security_group_id" {
  description = "Rotation function security group id."
  value       = module.rotation.security_group_id
}
