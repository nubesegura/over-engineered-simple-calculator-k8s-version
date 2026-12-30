# Offline: the AWS provider is mocked, nothing is created.
mock_provider "aws" {
  mock_data "aws_region" {
    defaults = { region = "us-east-2" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws", dns_suffix = "amazonaws.com" }
  }
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111122223333" }
  }
  mock_resource "aws_kms_key" {
    defaults = { arn = "arn:aws:kms:us-east-2:111122223333:key/00000000-0000-0000-0000-000000000000" }
  }
}

variables {
  context     = "oecalc"
  region_code = "useast2"
  env_type    = "dev"
}

run "table_and_key_from_empty" {
  command = apply

  assert {
    condition = (
      module.table.table_name == "tb-useast2-oecalc-eks-history-dev" &&
      module.table.effective_settings.billing_mode == "PAY_PER_REQUEST" &&
      module.table.effective_settings.pitr && module.table.effective_settings.deletion_protection &&
      length(module.table.effective_settings.alarm_names) == 0 &&
      module.key.alias_name == "alias/kms-useast2-oecalc-eks-history-dev" &&
      module.key.effective_settings.rotation && module.key.effective_settings.deletion_window_days == 30 &&
      length(module.key.effective_settings.via_services) == 0 && length(module.key.effective_settings.service_producers) == 0
    )
    error_message = "Table and key settings must equal history.yaml."
  }

  assert {
    condition = alltrue([for s in local.key_statements : s.condition.StringEquals == {
      "kms:ViaService" = ["dynamodb.us-east-2.amazonaws.com"], "kms:CallerAccount" = ["111122223333"]
    }])
    error_message = "The key is used by this account through DynamoDB only."
  }
}

run "import_needs_table_and_key" {
  command = plan

  variables {
    existing_table_name = "tb-useast2-oecalc-eks-history-dev"
  }

  expect_failures = [var.existing_table_name]
}
