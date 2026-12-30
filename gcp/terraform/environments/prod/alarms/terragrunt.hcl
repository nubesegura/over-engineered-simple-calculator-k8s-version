include "root" {
  path = find_in_parent_folders("root.hcl")
}

include "common" {
  path = "${dirname(find_in_parent_folders("root.hcl"))}/common/alarms.hcl"
}

# The mocked outputs only serve offline validation: a preview never uses them.
dependency "database" {
  config_path = "../database"
  mock_outputs = {
    instance_name = "sql-mock"
  }
  mock_outputs_allowed_terraform_commands = ["init", "validate"]
}

inputs = {
  sql_instance = dependency.database.outputs.instance_name
}
