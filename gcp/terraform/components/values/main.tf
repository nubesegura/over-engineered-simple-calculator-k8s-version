module "contracts" {
  source = "../contracts"

  bucket   = var.contract_bucket
  env_type = var.env_type
  context  = var.context
}

locals {
  postgres  = var.data_store == "postgres"
  workloads = concat(["calc", "history", "ingest"], local.postgres ? ["migrate"] : [])

  # Names of the values of gcp/chart. The platform accepts exactly these keys and checks each value against a pattern.
  values = merge(
    {
      "image.repository"    = var.image_repository
      "app.projectId"       = var.project_id
      "app.dataStore"       = var.data_store
      "app.allowedOrigin"   = var.allowed_origin
      "auth.userPoolId"     = var.cognito_user_pool_id
      "auth.appClientId"    = var.cognito_app_client_id
      "cursor.secretId"     = var.cursor_secret_id
      "ingest.subscription" = var.ingest_subscription
      "ingest.bucketName"   = var.ingest_bucket
    },
    { for name in local.workloads : "serviceAccounts.${name}.email" => module.contracts.service_accounts["sa-${var.context}-${var.part}-${name}"] },
    # One conditional per key: the two sides of a conditional must have the same attributes
    { for key, value in { "app.firestoreDatabase" = var.firestore_database } : key => value if !local.postgres },
    { for key, value in { "app.dbHost" = var.database_host, "app.dbName" = var.database_name } : key => value if local.postgres },
  )
}

resource "google_storage_bucket_object" "this" {
  bucket        = var.contract_bucket
  name          = "apps/calculator/gitops-values.json"
  content       = jsonencode(local.values)
  content_type  = "application/json"
  cache_control = "no-store"

  lifecycle {
    precondition {
      condition     = alltrue([for value in values(local.values) : try(length(value) > 0, false)])
      error_message = "Every value of the chosen data store is required."
    }
  }
}
