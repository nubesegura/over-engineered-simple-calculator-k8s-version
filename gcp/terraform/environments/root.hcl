# State, provider, labels and naming shared by every unit. The buckets belong to the baseline and are never created or
# changed here. Project values come only from the environment; a missing or malformed one stops the run.
locals {
  env    = read_terragrunt_config(find_in_parent_folders("env.hcl")).locals.env
  region = "us-central1"

  repository  = "over-engineered-simple-calculator-k8s-version"
  context     = "oecalc"
  part        = "gke" # segment that separates this version from the others of the calculator
  region_code = replace(local.region, "-", "")

  project_id     = regex("^[a-z][a-z0-9-]{4,28}[a-z0-9]$", get_env("GCP_PROJECT_ID"))
  project_number = regex("^[0-9]+$", get_env("GCP_PROJECT_NUMBER"))

  labels = {
    "team-owner"   = "nube-segura"
    "project-name" = "over-engineered-calculator"
    "app-name"     = "calc-api"
    "repo-name"    = local.repository
    "env-type"     = local.env
  }
}

generate "provider" {
  path      = "provider.tf"
  if_exists = "overwrite_terragrunt"
  contents  = <<EOF
provider "google" {
  project = "${local.project_id}"
  region  = "${local.region}"

  default_labels = {
%{for key, value in local.labels~}
    "${key}" = "${value}"
%{endfor~}
  }
}
EOF
}

remote_state {
  backend = "gcs"
  generate = {
    path      = "backend.tf"
    if_exists = "overwrite_terragrunt"
  }
  config = {
    bucket               = "bckt-${local.region_code}-baseline-tfstate-${local.project_number}-${local.env}"
    prefix               = "${local.repository}/${path_relative_to_include()}"
    skip_bucket_creation = true
  }
}

# Merged with the inputs of each unit. Every unit checks the version and environment of the contracts.
inputs = {
  context         = local.context
  part            = local.part
  region_code     = local.region_code
  region          = local.region
  env_type        = local.env
  project_id      = local.project_id
  project_number  = local.project_number
  labels          = local.labels
  contract_bucket = "bckt-${local.region_code}-baseline-contract-${local.project_number}-${local.env}"
}
