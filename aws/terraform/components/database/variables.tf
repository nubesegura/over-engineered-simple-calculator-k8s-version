variable "context" {
  type        = string
  description = "Functional context shared by every resource of the workload (naming segment)."
}

variable "region_code" {
  type        = string
  description = "Region code without dashes (naming segment)."
}

variable "env_type" {
  type        = string
  description = "Environment type, always the last segment of every name."
}

variable "private_subnet_ids_parameter" {
  type        = string
  description = "SSM parameter of the platform contract with the private subnets, zone a then zone b."
}

variable "permissions_boundary_name" {
  type        = string
  description = "Name of the baseline permissions boundary that the proxy role carries."
}

variable "database_security_group_id" {
  type        = string
  description = "Security group of the instance."
}

variable "proxy_security_group_id" {
  type        = string
  description = "Security group of the RDS Proxy."
}

variable "kms_key_arn" {
  type        = string
  description = "ARN of the data key."
}

variable "key_alias" {
  type        = string
  description = "Alias of the data key, named in the key statement of the proxy role."
}

variable "app_secret_arn" {
  type        = string
  description = "Secret of the application user, the only one the proxy reads."
}

variable "instance_class" {
  type        = string
  description = "Instance class."
}

variable "allocated_storage" {
  type        = number
  description = "Allocated storage in GB."
}

variable "db_name" {
  type        = string
  description = "Name of the initial database."
}

variable "database_port" {
  type        = number
  description = "PostgreSQL port."
}

variable "multi_az" {
  type        = bool
  description = "Standby copy in a second zone."
}

variable "backup_retention_days" {
  type        = number
  description = "Days of automated backups."
}

variable "deletion_protection" {
  type        = bool
  description = "Deletion protection of the instance."
}

variable "skip_final_snapshot" {
  type        = bool
  description = "true deletes the database without a final snapshot."
}

variable "delete_automated_backups" {
  type        = bool
  description = "true removes the automated backups with the instance."
}

variable "apply_immediately" {
  type        = bool
  description = "true applies changes at once instead of in the maintenance window."
}

variable "export_engine_logs" {
  type        = bool
  description = "Ship the engine logs to CloudWatch Logs."
}

variable "log_retention_days" {
  type        = number
  description = "Retention of the log groups in days."
}
