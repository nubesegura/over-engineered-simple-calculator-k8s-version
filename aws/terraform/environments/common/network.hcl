# Security groups of the database, the RDS Proxy and the rotation function.
locals {
  env_vars = read_terragrunt_config(find_in_parent_folders("env.hcl"))
}

terraform {
  source = "${get_repo_root()}/aws/terraform//components/network"
}

inputs = {
  vpc_id_parameter                 = local.env_vars.locals.parameters.VpcId
  node_security_group_id_parameter = local.env_vars.locals.parameters.NodeSecurityGroupId
  database_port                    = 5432
}
