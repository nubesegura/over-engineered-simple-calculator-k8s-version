# Ingestion bucket, queues and the ingest role. The retention days differ per environment and are set by the unit.
locals {
  # Mocks in a plan only when the caller asks (review-only, local previews): a deploy never plans with them.
  mock_commands = get_env("TG_ALLOW_MOCKS", "false") == "true" ? ["init", "validate", "plan", "show"] : ["init", "validate"]
  env_vars      = read_terragrunt_config(find_in_parent_folders("env.hcl"))
}

terraform {
  source = "${get_repo_root()}/aws/terraform//components/storage"
}

dependency "security" {
  config_path = "../security"
  mock_outputs = {
    key_arn          = "arn:aws:kms:us-east-2:111122223333:key/00000000-0000-0000-0000-000000000000"
    key_alias        = "alias/kms-mock"
    alerts_topic_arn = "arn:aws:sns:us-east-2:111122223333:sns-mock"
    app_secret_arn   = "arn:aws:secretsmanager:us-east-2:111122223333:secret:sm-mock-AbC123"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
}

dependency "history" {
  config_path = "../history"
  enabled     = local.env_vars.locals.data_store == "dynamodb"
  mock_outputs = {
    table_arn = "arn:aws:dynamodb:us-east-2:111122223333:table/tb-mock"
    key_arn   = "arn:aws:kms:us-east-2:111122223333:key/00000000-0000-0000-0000-000000000001"
    key_alias = "alias/kms-mock-history"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
}

inputs = {
  data_store        = local.env_vars.locals.data_store
  history_table_arn = try(dependency.history.outputs.table_arn, "")
  history_key_arn   = try(dependency.history.outputs.key_arn, "")
  history_key_alias = try(dependency.history.outputs.key_alias, "")

  cluster_name_parameter    = local.env_vars.locals.parameters.ClusterName
  namespace_parameter       = local.env_vars.locals.parameters.Namespace
  permissions_boundary_name = local.env_vars.locals.permissions_boundary_name
  force_destroy             = tobool(local.env_vars.locals.parameters.ForceDestroyData)
  max_receive_count         = 3

  kms_key_arn      = dependency.security.outputs.key_arn
  key_alias        = dependency.security.outputs.key_alias
  alerts_topic_arn = dependency.security.outputs.alerts_topic_arn
  app_secret_arn   = dependency.security.outputs.app_secret_arn
}
