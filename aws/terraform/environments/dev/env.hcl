# DEV environment configuration. This tree is deployed to dev only (prod stays on CloudFormation). Values that
# CloudFormation also needs are read from aws/parameters/dev.json, the same file it uses; here are only the ones that
# file does not hold.
locals {
  env        = "dev"
  aws_region = "us-east-2"

  parameter_file = jsondecode(file("${get_repo_root()}/aws/parameters/dev.json"))
  parameters     = local.parameter_file.Parameters
  tags           = local.parameter_file.Tags

  # Data store of the application, the same variable the pipeline and CloudFormation use. Unset means postgres.
  data_store = get_env("DATA_STORE", "") == "" ? "postgres" : get_env("DATA_STORE", "")

  # Permissions boundary that every role carries (owned by the account baseline, never created here).
  permissions_boundary_name = "iamp-useast2-baseline-boundary-org"

  # Delete behavior of a throwaway environment: no final snapshot, no backups left, changes at once, and secret names
  # freed at once (with a recovery window a destroyed environment could not be created again).
  db_skip_final_snapshot      = true
  db_delete_automated_backups = true
  db_apply_immediately        = true
  secret_recovery_window_days = 0

  # Environment only: GitHub secret SUPPORT_EMAIL in the workflows, untracked .env (sourced) in local runs.
  # The security unit stops plan and apply when it is empty.
  alert_email = get_env("SUPPORT_EMAIL", "")
}
