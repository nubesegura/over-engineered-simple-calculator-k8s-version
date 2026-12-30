# Key of the data of the calculator. Kept when the calculator is removed.
locals {
  env = read_terragrunt_config(find_in_parent_folders("env.hcl")).locals
}

terraform {
  source = "${get_repo_root()}/gcp/terraform//components/security"
}

inputs = {
  data_store = local.env.data_store
}
