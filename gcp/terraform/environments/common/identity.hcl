# Links the Kubernetes accounts to the Google accounts of the baseline.
locals {
  env = read_terragrunt_config(find_in_parent_folders("env.hcl")).locals
}

terraform {
  source = "${get_repo_root()}/gcp/terraform//components/identity"
}

inputs = {
  data_store = local.env.data_store
}
