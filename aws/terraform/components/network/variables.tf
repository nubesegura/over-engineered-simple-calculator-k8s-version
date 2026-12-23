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

variable "vpc_id_parameter" {
  type        = string
  description = "SSM parameter of the platform contract with the VPC id."
}

variable "node_security_group_id_parameter" {
  type        = string
  description = "SSM parameter of the platform contract with the node security group id."
}

variable "database_port" {
  type        = number
  description = "PostgreSQL port."
}
