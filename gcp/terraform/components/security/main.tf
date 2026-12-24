module "contracts" {
  source = "../contracts"

  bucket   = var.contract_bucket
  env_type = var.env_type
  context  = var.context
}

# Account that Cloud Storage uses to encrypt; the baseline created it
data "google_storage_project_service_account" "this" {}

locals {
  # Google services that encrypt with the key
  agents = merge(
    {
      secrets = "service-${var.project_number}@gcp-sa-secretmanager.iam.gserviceaccount.com"
      storage = data.google_storage_project_service_account.this.email_address
    },
    var.data_store == "postgres" ? { sql = "service-${var.project_number}@gcp-sa-cloud-sql.iam.gserviceaccount.com" } : {},
  )
}

# Shared block, pinned to a release tag. It never deletes a key.
module "keys" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/gcp/kms-keyring?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  location    = var.region

  keys = {
    data = {
      encrypter_decrypters = { for name, email in local.agents : name => "serviceAccount:${email}" }
    }
  }
}
