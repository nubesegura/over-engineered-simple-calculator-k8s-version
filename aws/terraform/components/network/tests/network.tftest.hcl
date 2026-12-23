# Offline: the AWS provider is mocked, nothing is created.
mock_provider "aws" {
  mock_data "aws_ssm_parameter" {
    defaults = { insecure_value = "sg-0123456789abcdef0" }
  }
}

override_data {
  target = data.aws_ssm_parameter.vpc_id
  values = { insecure_value = "vpc-0123456789abcdef0" }
}

variables {
  context                          = "oecalc"
  region_code                      = "useast2"
  env_type                         = "dev"
  vpc_id_parameter                 = "/platform/dev/network/vpc-id"
  node_security_group_id_parameter = "/platform/dev/network/node-security-group-id"
  database_port                    = 5432
}

run "three_groups_and_seven_rules" {
  command = apply

  assert {
    condition     = local.vpc_id == "vpc-0123456789abcdef0" && local.node_id == "sg-0123456789abcdef0"
    error_message = "The VPC and the node group come from their own parameters."
  }

  assert {
    condition = (
      module.database.security_group_name == "sgp-useast2-oecalc-eks-db-dev" &&
      module.proxy.security_group_name == "sgp-useast2-oecalc-eks-proxy-dev" &&
      module.rotation.security_group_name == "sgp-useast2-oecalc-eks-rotation-dev"
    )
    error_message = "Group names must equal network.yaml."
  }

  assert {
    condition = (
      join(",", sort(keys(module.database.ingress_rule_ids))) == "node,proxy,rotation" && length(module.database.egress_rule_ids) == 0 &&
      join(",", keys(module.proxy.ingress_rule_ids)) == "node" && join(",", keys(module.proxy.egress_rule_ids)) == "database" &&
      length(module.rotation.ingress_rule_ids) == 0 && join(",", sort(keys(module.rotation.egress_rule_ids))) == "database,https"
    )
    error_message = "Exactly the seven rules of network.yaml."
  }

  assert {
    condition = alltrue([
      for r in concat(values(local.database_ingress_rules), values(local.proxy_ingress_rules), values(local.proxy_egress_rules), [local.rotation_egress_rules.database]) :
      r.from_port == 5432 && r.to_port == 5432 && !contains(keys(r), "cidr_ipv4")
    ])
    error_message = "Database rules open the database port to groups only."
  }

  assert {
    condition = (
      local.database_ingress_rules.node.referenced_security_group_id == local.node_id &&
      local.database_ingress_rules.proxy.referenced_security_group_id == module.proxy.security_group_id &&
      local.database_ingress_rules.rotation.referenced_security_group_id == module.rotation.security_group_id &&
      local.proxy_ingress_rules.node.referenced_security_group_id == local.node_id &&
      local.proxy_egress_rules.database.referenced_security_group_id == module.database.security_group_id &&
      local.rotation_egress_rules.database.referenced_security_group_id == module.database.security_group_id &&
      local.rotation_egress_rules.https.from_port == 443 && local.rotation_egress_rules.https.to_port == 443
    )
    error_message = "Each rule names the group that network.yaml names."
  }
}
