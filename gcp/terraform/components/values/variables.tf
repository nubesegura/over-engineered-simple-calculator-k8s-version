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

variable "project_id" {
  type        = string
  description = "Project of the environment."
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

variable "image_repository" {
  type        = string
  description = "Repository of the image, without tag or digest."
}

variable "allowed_origin" {
  type        = string
  description = "Origin of the page that calls the API."

  validation {
    condition     = can(regex("^https://[a-z0-9.-]{1,200}$", var.allowed_origin))
    error_message = "allowed_origin must be https://<host>, without a path."
  }
}

variable "cognito_user_pool_id" {
  type        = string
  description = "User pool that signs the tokens; shared with the AWS version."

  validation {
    condition     = can(regex("^us-east-2_[A-Za-z0-9]{9}$", var.cognito_user_pool_id))
    error_message = "cognito_user_pool_id must be a pool of us-east-2."
  }
}

variable "cognito_app_client_id" {
  type        = string
  description = "Client of the user pool that the page uses."

  validation {
    condition     = can(regex("^[a-z0-9]{20,40}$", var.cognito_app_client_id))
    error_message = "cognito_app_client_id must be 20 to 40 lowercase letters or digits."
  }
}

variable "cursor_secret_id" {
  type        = string
  description = "Name of the secret with the cursor key."
}

variable "ingest_subscription" {
  type        = string
  description = "Name of the subscription of the CSV worker."
}

variable "ingest_bucket" {
  type        = string
  description = "Name of the ingestion bucket."
}

variable "firestore_database" {
  type        = string
  description = "Name of the Firestore database; null with postgres."
  default     = null
}

variable "database_host" {
  type        = string
  description = "Host name of the PostgreSQL instance; null with firestore."
  default     = null
}

variable "database_name" {
  type        = string
  description = "Name of the PostgreSQL database; null with firestore."
  default     = null
}
