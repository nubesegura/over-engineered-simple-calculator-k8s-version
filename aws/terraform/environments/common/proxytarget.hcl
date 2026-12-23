# Target of the RDS Proxy, applied after the migration.
locals {
  # Mocks in a plan only when the caller asks (review-only, local previews): a deploy never plans with them.
  mock_commands = get_env("TG_ALLOW_MOCKS", "false") == "true" ? ["init", "validate", "plan", "show"] : ["init", "validate"]
}

terraform {
  source = "${get_repo_root()}/aws/terraform//components/proxytarget"
}

dependency "database" {
  config_path = "../database"
  mock_outputs = {
    proxy_name = "rdsp-mock"
    identifier = "rds-mock"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
}

inputs = {
  proxy_name          = dependency.database.outputs.proxy_name
  instance_identifier = dependency.database.outputs.identifier
}
