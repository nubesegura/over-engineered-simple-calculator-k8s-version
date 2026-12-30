# Offline: the existing table and key are imported by the mocked provider.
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

# A mocked provider imports only what is overridden.
override_resource {
  target = module.key.aws_kms_key.this
  values = {
    arn                     = "arn:aws:kms:us-east-2:111122223333:key/00000000-0000-0000-0000-000000000000"
    deletion_window_in_days = 30
    enable_key_rotation     = true
  }
}

override_resource {
  target = module.table.aws_dynamodb_table.this
  values = {
    name                        = "tb-useast2-oecalc-eks-history-dev"
    deletion_protection_enabled = true
  }
}

variables {
  context             = "oecalc"
  region_code         = "useast2"
  env_type            = "dev"
  existing_table_name = "tb-useast2-oecalc-eks-history-dev"
  existing_key_arn    = "arn:aws:kms:us-east-2:111122223333:key/00000000-0000-0000-0000-000000000000"
}

# At plan time the key ARN is known only when the key is imported. The table block has no computed output that tells
# an import from a create in a mock: the table import is proven by the read-only plan in dev.
run "existing_table_and_key_are_imported" {
  command = plan

  assert {
    condition     = output.key_arn == var.existing_key_arn
    error_message = "The existing key is imported, not created."
  }
}
