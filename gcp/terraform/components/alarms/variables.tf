variable "context" {
  type        = string
  description = "Functional context of the calculator (naming segment)."
}

variable "part" {
  type        = string
  description = "Part of the context that separates this version from the others (naming segment)."
}

variable "region_code" {
  type        = string
  description = "Region code without dashes (naming segment)."
}

variable "env_type" {
  type        = string
  description = "Environment type, always the last segment of every name."
}

variable "contract_bucket" {
  type        = string
  description = "Bucket with the contracts of the baseline and the platform."
}

variable "labels" {
  type        = map(string)
  description = "Labels of the resources to which the provider does not add its own."
}

variable "data_store" {
  type        = string
  description = "Data store of the environment."

  validation {
    condition     = contains(["firestore", "postgres"], var.data_store)
    error_message = "data_store must be firestore or postgres."
  }
}

variable "subscription" {
  type        = string
  description = "Name of the subscription of the CSV worker."
}

variable "dead_letter_subscription" {
  type        = string
  description = "Name of the subscription that keeps the failed messages."
}

variable "firestore_database" {
  type        = string
  description = "Name of the Firestore database; null with postgres."
  default     = null
}

variable "sql_instance" {
  type        = string
  description = "Name of the PostgreSQL instance; null with firestore."
  default     = null
}
