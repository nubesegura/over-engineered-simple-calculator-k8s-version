# Registers the instance in the default target group of the RDS Proxy. Applied after the migration has created the
# application user; Terraform does not wait for the target to be healthy, the pipeline does.
resource "aws_db_proxy_default_target_group" "this" {
  db_proxy_name = var.proxy_name

  connection_pool_config {
    max_connections_percent      = 90
    max_idle_connections_percent = 50
    connection_borrow_timeout    = 120
  }
}

resource "aws_db_proxy_target" "this" {
  db_proxy_name          = var.proxy_name
  target_group_name      = aws_db_proxy_default_target_group.this.name
  db_instance_identifier = var.instance_identifier
}
