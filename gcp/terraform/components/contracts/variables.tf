variable "bucket" {
  type        = string
  description = "Bucket with the contracts of the baseline and the platform."
}

variable "env_type" {
  type        = string
  description = "Environment that the contracts must belong to."
}

variable "context" {
  type        = string
  description = "Context that the platform must have registered for the calculator."
}
