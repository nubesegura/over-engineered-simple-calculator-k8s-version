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

variable "node_role_name_parameter" {
  type        = string
  description = "SSM parameter of the platform contract with the name of the node role, the only one that pulls."
}

variable "kms_key_arn" {
  type        = string
  description = "ARN of the data key that encrypts the images."
}

variable "images_to_keep" {
  type        = number
  description = "Number of images kept by the lifecycle policy."
}

variable "force_delete" {
  type        = bool
  description = "true deletes the repository on destroy even when it holds images."
}
