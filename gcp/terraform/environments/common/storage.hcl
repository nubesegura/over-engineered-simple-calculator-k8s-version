# Bucket and queue of the CSV ingestion.
locals {
  env = read_terragrunt_config(find_in_parent_folders("env.hcl")).locals
}

terraform {
  source = "${get_repo_root()}/gcp/terraform//components/storage"
}

# The mocked outputs only serve offline validation: a preview never uses them.
dependency "security" {
  config_path = "../security"
  mock_outputs = {
    data_key_id = "projects/mock/locations/us-central1/keyRings/mock/cryptoKeys/data"
  }
  mock_outputs_allowed_terraform_commands = ["init", "validate"]
}

inputs = {
  data_key_id         = dependency.security.outputs.data_key_id
  deletion_protection = local.env.deletion_protection
  retention_days      = local.env.retention_days
}
