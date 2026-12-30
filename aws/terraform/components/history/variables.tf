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

  validation {
    condition     = var.env_type == "dev"
    error_message = "The history table exists in dev only."
  }
}

variable "existing_table_name" {
  type        = string
  description = "Name of the history table that already exists outside the state, to import it; empty creates it."
  default     = ""

  validation {
    condition     = var.existing_table_name == "" || var.existing_table_name == "tb-${var.region_code}-${var.context}-eks-history-${var.env_type}"
    error_message = "existing_table_name must be empty or the name of the history table of this environment."
  }

  validation {
    condition     = (var.existing_table_name == "") == (var.existing_key_arn == "")
    error_message = "existing_table_name and existing_key_arn are given together or not at all."
  }
}

variable "existing_key_arn" {
  type        = string
  description = "ARN of the key that encrypts the existing table, to import it; empty creates a key."
  default     = ""

  validation {
    condition     = var.existing_key_arn == "" || can(regex("^arn:aws[a-z-]*:kms:[a-z0-9-]+:[0-9]{12}:key/[0-9a-f-]{36}$", var.existing_key_arn))
    error_message = "existing_key_arn must be empty or the ARN of a key."
  }
}
