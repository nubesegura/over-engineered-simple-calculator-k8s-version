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

variable "data_key_id" {
  type        = string
  description = "Full id of the key that encrypts the data of the calculator."
}

variable "deletion_protection" {
  type        = bool
  description = "Stop the removal of what this unit creates. To remove it, set false and apply first."
}

variable "retention_days" {
  type        = object({ incoming = number, processed = number, rejected = number, reports = number })
  description = "Days that the files of each folder are kept."
}

variable "max_delivery_attempts" {
  type        = number
  description = "Deliveries of a message before it goes to the dead-letter topic; the service counts them approximately."
  default     = 5

  validation {
    condition     = var.max_delivery_attempts >= 5 && var.max_delivery_attempts <= 100
    error_message = "max_delivery_attempts must be 5 to 100, the limits of Pub/Sub."
  }
}
