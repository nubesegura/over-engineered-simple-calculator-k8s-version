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

variable "proxy_name" {
  type        = string
  description = "Name of the RDS Proxy."
}

variable "instance_identifier" {
  type        = string
  description = "Identifier of the database instance to register."
}
