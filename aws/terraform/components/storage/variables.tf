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

variable "cluster_name_parameter" {
  type        = string
  description = "SSM parameter of the platform contract with the cluster name."
}

variable "namespace_parameter" {
  type        = string
  description = "SSM parameter of the platform contract with the namespace of the application."
}

variable "permissions_boundary_name" {
  type        = string
  description = "Name of the baseline permissions boundary that every role carries."
}

variable "kms_key_arn" {
  type        = string
  description = "ARN of the data key."
}

variable "key_alias" {
  type        = string
  description = "Alias of the data key, named in the key statements."
}

variable "alerts_topic_arn" {
  type        = string
  description = "ARN of the alerts topic."
}

variable "app_secret_arn" {
  type        = string
  description = "ARN of the application secret."
  default     = ""
}

variable "force_destroy" {
  type        = bool
  description = "true deletes the bucket on destroy even when it holds files."
}

variable "max_receive_count" {
  type        = number
  description = "Receives of a message before it moves to the dead-letter queue."
}

variable "processed_retention_days" {
  type        = number
  description = "Days that processed files are kept."
}

variable "rejected_retention_days" {
  type        = number
  description = "Days that rejected files are kept."
}

variable "reports_retention_days" {
  type        = number
  description = "Days that reports are kept."
}


variable "data_store" {
  type        = string
  description = "Data store of the application: postgres, or dynamodb (dev only)."
  default     = "postgres"

  validation {
    condition     = contains(["postgres", "dynamodb"], var.data_store) && (var.data_store == "postgres" || var.env_type == "dev")
    error_message = "data_store must be postgres, or dynamodb in dev only."
  }
}

variable "history_table_arn" {
  type        = string
  description = "ARN of the history table (dynamodb only)."
  default     = ""
}

variable "history_key_arn" {
  type        = string
  description = "ARN of the key of the history table (dynamodb only)."
  default     = ""
}

variable "history_key_alias" {
  type        = string
  description = "Alias of the key of the history table (dynamodb only)."
  default     = ""
}
