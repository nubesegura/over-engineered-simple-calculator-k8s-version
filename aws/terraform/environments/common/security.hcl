# Data key, alerts topic, log group of the pods and the application secrets.
locals {
  env_vars = read_terragrunt_config(find_in_parent_folders("env.hcl"))

  # An empty SUPPORT_EMAIL would delete a confirmed subscription on the next apply: plan and apply stop without it.
  offline = contains(["init", "validate", "output", "show", "destroy", "state"], get_terraform_command())
  alert_email = (
    local.env_vars.locals.alert_email != "" ? local.env_vars.locals.alert_email :
    local.offline ? "" : tonumber("owner action: SUPPORT_EMAIL is empty (source the untracked .env)")
  )
}

terraform {
  source = "${get_repo_root()}/aws/terraform//components/security"
}

inputs = {
  data_store              = local.env_vars.locals.data_store
  log_retention_days      = tonumber(local.env_vars.locals.parameters.LogRetentionDays)
  log_deletion_protection = tobool(local.env_vars.locals.parameters.LogDeletionProtection)

  kms_deletion_window_days    = tonumber(local.env_vars.locals.parameters.KmsDeletionWindowDays)
  secret_recovery_window_days = local.env_vars.locals.secret_recovery_window_days
  alert_email                 = local.alert_email
}
