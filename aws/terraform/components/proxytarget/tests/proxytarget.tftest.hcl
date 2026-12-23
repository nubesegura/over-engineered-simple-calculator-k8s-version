# Offline: the AWS provider is mocked, nothing is created.
mock_provider "aws" {
  mock_resource "aws_db_proxy_default_target_group" {
    defaults = { name = "default" }
  }
}

variables {
  context             = "oecalc"
  region_code         = "useast2"
  env_type            = "dev"
  proxy_name          = "rdsp-useast2-oecalc-eks-dev"
  instance_identifier = "rds-useast2-oecalc-eks-dev"
}

run "target_and_pool" {
  command = apply

  assert {
    condition = length(aws_db_proxy_default_target_group.this.connection_pool_config) == 1 && alltrue([for p in aws_db_proxy_default_target_group.this.connection_pool_config : (
      p.max_connections_percent == 90 && p.max_idle_connections_percent == 50 && p.connection_borrow_timeout == 120
    )])
    error_message = "Pool settings must equal proxytarget.yaml."
  }

  assert {
    condition = (
      aws_db_proxy_default_target_group.this.db_proxy_name == var.proxy_name &&
      aws_db_proxy_target.this.db_proxy_name == var.proxy_name && aws_db_proxy_target.this.db_instance_identifier == var.instance_identifier
    )
    error_message = "The instance is registered in the proxy of this application."
  }
}
