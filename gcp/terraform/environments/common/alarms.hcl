# Alerts of the calculator, sent to the channel of the baseline. The unit of the data store is a dependency of each
# environment.
locals {
  env = read_terragrunt_config(find_in_parent_folders("env.hcl")).locals
}

terraform {
  source = "${get_repo_root()}/gcp/terraform//components/alarms"
}

# The mocked outputs only serve offline validation: a preview never uses them.
dependency "storage" {
  config_path = "../storage"
  mock_outputs = {
    subscription_name             = "sub-mock"
    dead_letter_subscription_name = "sub-mock-dlq"
  }
  mock_outputs_allowed_terraform_commands = ["init", "validate"]
}

inputs = {
  data_store               = local.env.data_store
  subscription             = dependency.storage.outputs.subscription_name
  dead_letter_subscription = dependency.storage.outputs.dead_letter_subscription_name
}
