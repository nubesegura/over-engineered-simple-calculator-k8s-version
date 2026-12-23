# PostgreSQL instance and RDS Proxy.
locals {
  # Mocks in a plan only when the caller asks (review-only, local previews): a deploy never plans with them.
  mock_commands = get_env("TG_ALLOW_MOCKS", "false") == "true" ? ["init", "validate", "plan", "show"] : ["init", "validate"]
  env_vars      = read_terragrunt_config(find_in_parent_folders("env.hcl"))
}

terraform {
  source = "${get_repo_root()}/aws/terraform//components/database"
}

dependency "security" {
  config_path = "../security"
  mock_outputs = {
    key_arn        = "arn:aws:kms:us-east-2:111122223333:key/00000000-0000-0000-0000-000000000000"
    key_alias      = "alias/kms-mock"
    app_secret_arn = "arn:aws:secretsmanager:us-east-2:111122223333:secret:sm-mock-AbC123"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
}

dependency "network" {
  config_path = "../network"
  mock_outputs = {
    database_security_group_id = "sg-00000000000000000"
    proxy_security_group_id    = "sg-11111111111111111"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
}

inputs = {
  private_subnet_ids_parameter = local.env_vars.locals.parameters.PrivateSubnetIds
  permissions_boundary_name    = local.env_vars.locals.permissions_boundary_name

  instance_class    = "db.t4g.micro"
  allocated_storage = 20
  db_name           = "calculator"
  database_port     = 5432

  multi_az                 = tobool(local.env_vars.locals.parameters.DbMultiAz)
  backup_retention_days    = tonumber(local.env_vars.locals.parameters.DbBackupRetentionDays)
  deletion_protection      = tobool(local.env_vars.locals.parameters.DbDeletionProtection)
  export_engine_logs       = tobool(local.env_vars.locals.parameters.EnableDbLogExports)
  log_retention_days       = tonumber(local.env_vars.locals.parameters.LogRetentionDays)
  skip_final_snapshot      = local.env_vars.locals.db_skip_final_snapshot
  delete_automated_backups = local.env_vars.locals.db_delete_automated_backups
  apply_immediately        = local.env_vars.locals.db_apply_immediately

  database_security_group_id = dependency.network.outputs.database_security_group_id
  proxy_security_group_id    = dependency.network.outputs.proxy_security_group_id
  kms_key_arn                = dependency.security.outputs.key_arn
  key_alias                  = dependency.security.outputs.key_alias
  app_secret_arn             = dependency.security.outputs.app_secret_arn
}
