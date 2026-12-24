# Values that the platform passes to the chart. The unit of the data store is a dependency of each environment.
locals {
  env = read_terragrunt_config(find_in_parent_folders("env.hcl")).locals
}

terraform {
  source = "${get_repo_root()}/gcp/terraform//components/values"
}

# The mocked outputs only serve offline validation: a preview never uses them.
dependency "registry" {
  config_path = "../registry"
  mock_outputs = {
    image_repository = "us-central1-docker.pkg.dev/mock/mock/calculator"
  }
  mock_outputs_allowed_terraform_commands = ["init", "validate"]
}

dependency "cursor" {
  config_path = "../cursor"
  mock_outputs = {
    secret_id = "sm-oecalc-mock"
  }
  mock_outputs_allowed_terraform_commands = ["init", "validate"]
}

dependency "storage" {
  config_path = "../storage"
  mock_outputs = {
    bucket_name       = "bckt-mock"
    subscription_name = "sub-mock"
  }
  mock_outputs_allowed_terraform_commands = ["init", "validate"]
}

# The platform reads the values once published, so the identities must work by then.
dependencies {
  paths = ["../identity"]
}

inputs = {
  data_store          = local.env.data_store
  image_repository    = dependency.registry.outputs.image_repository
  cursor_secret_id    = dependency.cursor.outputs.secret_id
  ingest_bucket       = dependency.storage.outputs.bucket_name
  ingest_subscription = dependency.storage.outputs.subscription_name

  # The page and the users are the ones of the AWS version
  allowed_origin        = jsondecode(file("${get_repo_root()}/aws/parameters/${local.env.env}.json")).Parameters.WebOrigin
  cognito_user_pool_id  = get_env("COGNITO_USER_POOL_ID")
  cognito_app_client_id = get_env("COGNITO_APP_CLIENT_ID")
}
