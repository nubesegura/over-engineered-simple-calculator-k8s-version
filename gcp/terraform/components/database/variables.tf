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

variable "project_id" {
  type        = string
  description = "Project of the environment."
}

variable "contract_bucket" {
  type        = string
  description = "Bucket with the contracts of the baseline and the platform."
}

variable "data_key_id" {
  type        = string
  description = "Full id of the key that encrypts the data of the calculator."
}

variable "labels" {
  type        = map(string)
  description = "Labels of the resources to which the provider does not add its own."
}

variable "deletion_protection" {
  type        = bool
  description = "Stop the removal of what this unit creates. To remove it, set false and apply first."
}
