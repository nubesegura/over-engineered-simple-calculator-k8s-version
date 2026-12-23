# Image repository.
locals {
  # Mocks in a plan only when the caller asks (review-only, local previews): a deploy never plans with them.
  mock_commands = get_env("TG_ALLOW_MOCKS", "false") == "true" ? ["init", "validate", "plan", "show"] : ["init", "validate"]
  env_vars      = read_terragrunt_config(find_in_parent_folders("env.hcl"))
}

terraform {
  source = "${get_repo_root()}/aws/terraform//components/registry"
}

dependency "security" {
  config_path = "../security"
  mock_outputs = {
    key_arn = "arn:aws:kms:us-east-2:111122223333:key/00000000-0000-0000-0000-000000000000"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
}

inputs = {
  node_role_name_parameter = local.env_vars.locals.parameters.PlatformNodeRoleName
  images_to_keep           = tonumber(local.env_vars.locals.parameters.ImagesToKeep)
  force_delete             = tobool(local.env_vars.locals.parameters.ForceDestroyData)
  kms_key_arn              = dependency.security.outputs.key_arn
}
