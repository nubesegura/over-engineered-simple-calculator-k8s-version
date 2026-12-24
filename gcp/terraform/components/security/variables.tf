variable "context" {
  type        = string
  description = "Functional context of the calculator (naming segment)."
}

variable "region_code" {
  type        = string
  description = "Region code without dashes (naming segment)."
}

variable "env_type" {
  type        = string
  description = "Environment type, always the last segment of every name."
}

variable "region" {
  type        = string
  description = "Region of the resources."
}

variable "project_number" {
  type        = string
  description = "Number of the project."
}

variable "contract_bucket" {
  type        = string
  description = "Bucket with the contracts of the baseline and the platform."
}

variable "data_store" {
  type        = string
  description = "Data store of the environment."

  validation {
    condition     = contains(["firestore", "postgres"], var.data_store)
    error_message = "data_store must be firestore or postgres."
  }
}
