# Rotation function of the application secret and its schedule.
locals {
  # Mocks in a plan only when the caller asks (review-only, local previews): a deploy never plans with them.
  mock_commands = get_env("TG_ALLOW_MOCKS", "false") == "true" ? ["init", "validate", "plan", "show"] : ["init", "validate"]
  env_vars      = read_terragrunt_config(find_in_parent_folders("env.hcl"))

  # Function package, built and uploaded before the plan:
  #   TG_ROTATION_ZIP      absolute path of the zip that scripts/package_rotation.py writes
  #   TG_ARTIFACT_BUCKET   name read from SSM /addons/org/sam-artifacts/bucket-name
  # Upload it to the key below (the SHA-256 in hex of the zip) before applying.
  zip    = get_env("TG_ROTATION_ZIP", "")
  bucket = get_env("TG_ARTIFACT_BUCKET", "")
  prefix = "over-engineered-simple-calculator-k8s-version/${local.env_vars.locals.env}/rotation"

  # Commands that never write the function accept placeholders, review-only and destroy plans included; a deploy stops
  # without the real values.
  placeholders = (
    contains(["init", "validate", "output", "show", "destroy", "state"], get_terraform_command()) ||
    contains(get_terraform_cli_args(), "-destroy") || get_env("TG_DESTROY", "false") == "true" ||
    (get_env("TG_ALLOW_MOCKS", "false") == "true" && get_terraform_command() == "plan")
  )
  missing = "set TG_ROTATION_ZIP and TG_ARTIFACT_BUCKET before plan or apply"
}

terraform {
  source = "${get_repo_root()}/aws/terraform//components/rotation"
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

dependency "network" {
  config_path = "../network"
  mock_outputs = {
    rotation_security_group_id = "sg-00000000000000000"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
}

dependency "database" {
  config_path = "../database"
  mock_outputs = {
    master_secret_arn = "arn:aws:secretsmanager:us-east-2:111122223333:secret:sm-mock-AbC123"
    address           = "mock.example.invalid"
    db_name           = "calculator"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
}

inputs = {
  private_subnet_ids_parameter   = local.env_vars.locals.parameters.PrivateSubnetIds
  permissions_boundary_name      = local.env_vars.locals.permissions_boundary_name
  log_retention_days             = tonumber(local.env_vars.locals.parameters.LogRetentionDays)
  rotation_window_start_hour_utc = tonumber(local.env_vars.locals.parameters.RotationWindowStartHourUtc)
  rotation_window_duration       = local.env_vars.locals.parameters.RotationWindowDuration
  database_port                  = 5432

  security_group_id = dependency.network.outputs.rotation_security_group_id
  kms_key_arn       = dependency.security.outputs.key_arn
  key_alias         = dependency.security.outputs.key_alias
  alerts_topic_arn  = dependency.security.outputs.alerts_topic_arn
  app_secret_arn    = dependency.security.outputs.app_secret_arn
  master_secret_arn = dependency.database.outputs.master_secret_arn
  database_address  = dependency.database.outputs.address
  database_name     = dependency.database.outputs.db_name

  artifact = {
    bucket     = local.bucket != "" ? local.bucket : local.placeholders ? "placeholder-artifacts" : tonumber(local.missing)
    key        = local.zip != "" ? "${local.prefix}/${filesha256(local.zip)}.zip" : local.placeholders ? "placeholder.zip" : tonumber(local.missing)
    sha256_b64 = local.zip != "" ? filebase64sha256(local.zip) : local.placeholders ? base64sha256("placeholder") : tonumber(local.missing)
  }
}
