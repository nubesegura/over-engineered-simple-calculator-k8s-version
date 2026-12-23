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
  description = "Name of the baseline permissions boundary that the function role carries."
}

variable "security_group_id" {
  type        = string
  description = "Security group of the function (443 and the database)."
}

variable "kms_key_arn" {
  type        = string
  description = "ARN of the data key."
}

variable "key_alias" {
  type        = string
  description = "Alias of the data key, named in the key statement of the role."
}

variable "alerts_topic_arn" {
  type        = string
  description = "ARN of the alerts topic."
}

variable "app_secret_arn" {
  type        = string
  description = "Secret that the function rotates."
}

variable "master_secret_arn" {
  type        = string
  description = "Master secret, read by the function."
}

variable "database_address" {
  type        = string
  description = "DNS name of the instance, not the proxy."
}

variable "database_port" {
  type        = number
  description = "PostgreSQL port."
}

variable "database_name" {
  type        = string
  description = "Name of the database."
}

variable "artifact" {
  type        = object({ bucket = string, key = string, sha256_b64 = string })
  description = "Uploaded function package and the SHA-256 of the zip."
}

variable "rotation_window_start_hour_utc" {
  type        = number
  description = "Start hour (UTC) of the rotation window, inside the hours with NAT."
}

variable "rotation_window_duration" {
  type        = string
  description = "Length of the rotation window, for example 8h."
}

variable "log_retention_days" {
  type        = number
  description = "Retention of the function log group in days."
}

