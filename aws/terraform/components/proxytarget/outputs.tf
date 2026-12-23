output "proxy_name" {
  description = "Name of the RDS Proxy whose target was registered."
  value       = aws_db_proxy_target.this.db_proxy_name
}
