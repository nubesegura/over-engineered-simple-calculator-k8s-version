output "instance_name" {
  description = "Name of the instance."
  value       = google_sql_database_instance.this.name
}

output "host" {
  description = "Host name of the instance, the one in its certificate. It waits for the record that resolves it."
  value       = trimsuffix(google_dns_record_set.this.name, ".")
}

output "database_name" {
  description = "Name of the database. It waits for the users of the workloads."
  value       = google_sql_database.this.name

  depends_on = [google_sql_user.workload]
}
