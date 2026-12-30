module "contracts" {
  source = "../contracts"

  bucket   = var.contract_bucket
  env_type = var.env_type
  context  = var.context
}

locals {
  readers = { history = "serviceAccount:${module.contracts.service_accounts["sa-${var.context}-${var.part}-history"]}" }
}

# New on every run, but only written when the version changes; it never reaches the plan or the state
ephemeral "random_password" "cursor_key" {
  length  = 64
  special = false
}

# Shared block, pinned to a release tag.
module "cursor_key" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/gcp/secret?ref=v1.0.0"

  context             = var.context
  env_type            = var.env_type
  descriptor          = "${var.part}-cursor-key"
  location            = var.region
  kms_key_id          = var.data_key_id
  deletion_protection = var.deletion_protection

  secret_value         = ephemeral.random_password.cursor_key.result
  secret_value_version = var.cursor_key_version

  accessors = local.readers
}
