variable "context" {
  type        = string
  description = "Functional context of the calculator (naming segment)."
}

variable "part" {
  type        = string
  description = "Part of the context that separates this version from the others (naming segment)."
}

variable "env_type" {
  type        = string
  description = "Environment type, always the last segment of every name."
}

variable "region" {
  type        = string
  description = "Region of the resources."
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

variable "cursor_key_version" {
  type        = number
  description = "Raise it to create a new key; the pages already open then lose their cursor."
  default     = 1
}
