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

variable "alerts_topic_arn" {
  type        = string
  description = "ARN of the alerts topic, the action of every alarm."
}

variable "instance_identifier" {
  type        = string
  description = "Identifier of the database instance."
  default     = ""
}

variable "proxy_name" {
  type        = string
  description = "Name of the RDS Proxy."
  default     = ""
}

variable "ingest_queue_name" {
  type        = string
  description = "Name of the ingestion queue."
}

variable "dead_letter_queue_name" {
  type        = string
  description = "Name of the dead-letter queue."
}

variable "alb_5xx_threshold" {
  type        = number
  description = "5XX responses in 5 minutes at or above which the alarms fire."
}

variable "rds_free_storage_bytes_threshold" {
  type        = number
  description = "Free storage in bytes below which the alarm fires."
}

variable "rds_connections_threshold" {
  type        = number
  description = "Database connections above which the alarm fires."
}

variable "rds_cpu_percent_threshold" {
  type        = number
  description = "CPU percent at or above which the alarm fires."
}

variable "rds_freeable_memory_bytes_threshold" {
  type        = number
  description = "Freeable memory in bytes below which the alarm fires."
}

variable "queue_oldest_message_seconds_threshold" {
  type        = number
  description = "Age of the oldest message above which the alarm fires."
}

# Dimensions that exist only after the release; the formats are the AllowedPattern values of alarms.yaml.
variable "load_balancer_dimension" {
  type        = string
  description = "LoadBalancer dimension (app/NAME/ID) of the load balancer of the application."

  validation {
    condition     = can(regex("^app/[A-Za-z0-9-]{1,32}/[0-9a-f]{16}$", var.load_balancer_dimension))
    error_message = "load_balancer_dimension must look like app/NAME/16 hexadecimal characters."
  }
}

variable "target_group_dimensions" {
  type        = object({ add = string, sub = string, mul = string, div = string, history = string })
  description = "TargetGroup dimension (targetgroup/NAME/ID) of each service."

  validation {
    condition     = alltrue([for d in values(var.target_group_dimensions) : can(regex("^targetgroup/[A-Za-z0-9-]{1,32}/[0-9a-f]{16}$", d))])
    error_message = "each target group dimension must look like targetgroup/NAME/16 hexadecimal characters."
  }
}

variable "data_store" {
  type        = string
  description = "Data store of the application: postgres, or dynamodb (dev only)."
  default     = "postgres"

  validation {
    condition     = contains(["postgres", "dynamodb"], var.data_store) && (var.data_store == "postgres" || var.env_type == "dev")
    error_message = "data_store must be postgres, or dynamodb in dev only."
  }
}

variable "history_table_name" {
  type        = string
  description = "Name of the history table (dynamodb only)."
  default     = ""
}

variable "latency_p99_seconds_threshold" {
  type        = number
  description = "p99 response time in seconds above which the latency alarm fires."
}

variable "latency_low_sample_rule" {
  type        = string
  description = "What the latency alarm does with periods that hold too few requests: evaluate or ignore."
}
