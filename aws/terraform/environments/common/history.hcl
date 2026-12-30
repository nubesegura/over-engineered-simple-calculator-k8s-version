# History table and its key (DATA_STORE=dynamodb only). They outlive Destroy DEV: no destroy of this unit runs.
prevent_destroy = true

terraform {
  source = "${get_repo_root()}/aws/terraform//components/history"
}

# Given by the pipeline when the table and its key exist in AWS: the plan imports them when the state does not hold them.
inputs = {
  existing_table_name = get_env("HISTORY_TABLE_NAME", "")
  existing_key_arn    = get_env("HISTORY_KEY_ARN", "")
}
