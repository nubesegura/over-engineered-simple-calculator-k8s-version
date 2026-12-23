output "proxy_endpoint" {
  description = "Endpoint of the RDS Proxy (what the pods connect to)."
  value       = aws_db_proxy.this.endpoint
}

output "proxy_name" {
  description = "Name of the RDS Proxy."
  value       = aws_db_proxy.this.name
}

output "address" {
  description = "DNS name of the instance (migration job and rotation function only)."
  value       = module.instance.address
}

output "db_name" {
  description = "Name of the database."
  value       = module.instance.db_name
}

output "identifier" {
  description = "Identifier of the instance."
  value       = module.instance.identifier
}

output "master_secret_arn" {
  description = "ARN of the master secret created and managed by RDS."
  value       = module.instance.master_secret_arn
}
