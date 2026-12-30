# Security groups of the database, the RDS Proxy and the rotation function, with their rules. The VPC and the node
# security group belong to the platform: no rule is written on a group of the platform. The group descriptions force a
# replacement: do not edit them.
data "aws_ssm_parameter" "vpc_id" {
  name = var.vpc_id_parameter
}

data "aws_ssm_parameter" "node_security_group_id" {
  name = var.node_security_group_id_parameter
}

locals {
  # Ids, not secrets.
  vpc_id  = data.aws_ssm_parameter.vpc_id.insecure_value
  node_id = data.aws_ssm_parameter.node_security_group_id.insecure_value
  port    = var.database_port

  database_ingress_rules = {
    node     = { description = "PostgreSQL from the nodes (migration job)", from_port = local.port, to_port = local.port, referenced_security_group_id = local.node_id }
    proxy    = { description = "PostgreSQL from the proxy", from_port = local.port, to_port = local.port, referenced_security_group_id = module.proxy.security_group_id }
    rotation = { description = "PostgreSQL from the rotation function", from_port = local.port, to_port = local.port, referenced_security_group_id = module.rotation.security_group_id }
  }
  proxy_ingress_rules = {
    node = { description = "PostgreSQL from the nodes", from_port = local.port, to_port = local.port, referenced_security_group_id = local.node_id }
  }
  proxy_egress_rules = {
    database = { description = "Proxy to the database", from_port = local.port, to_port = local.port, referenced_security_group_id = module.database.security_group_id }
  }
  rotation_egress_rules = {
    https    = { description = "HTTPS egress (Secrets Manager through the NAT)", from_port = 443, to_port = 443, cidr_ipv4 = "0.0.0.0/0" }
    database = { description = "Rotation function to the database", from_port = local.port, to_port = local.port, referenced_security_group_id = module.database.security_group_id }
  }
}

module "database" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/security-group?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  descriptor  = "eks-db"
  description = "PostgreSQL: database port only from the proxy, the nodes and the rotation function"
  vpc_id      = local.vpc_id

  ingress_rules = local.database_ingress_rules
}

module "proxy" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/security-group?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  descriptor  = "eks-proxy"
  description = "RDS Proxy: database port from the nodes, egress to the database only"
  vpc_id      = local.vpc_id

  ingress_rules = local.proxy_ingress_rules
  egress_rules  = local.proxy_egress_rules
}

module "rotation" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/security-group?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  descriptor  = "eks-rotation"
  description = "Rotation function: no ingress, egress 443 and the database"
  vpc_id      = local.vpc_id

  egress_rules = local.rotation_egress_rules
}
