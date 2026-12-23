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

variable "kms_deletion_window_days" {
  type        = number
  description = "Waiting period of a scheduled key deletion, 7 to 30 days."
}

variable "secret_recovery_window_days" {
  type        = number
  description = "Days a deleted secret stays recoverable (its name stays reserved); 0 deletes it at once."
}

variable "alert_email" {
  type        = string
  description = "Support e-mail of the alerts subscription; empty creates no subscription. Never written in the repository."
  default     = ""
  sensitive   = true
}
