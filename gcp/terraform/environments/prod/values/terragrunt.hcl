include "root" {
  path = find_in_parent_folders("root.hcl")
}

include "common" {
  path = "${dirname(find_in_parent_folders("root.hcl"))}/common/values.hcl"
}

# The mocked outputs only serve offline validation: a preview never uses them.
dependency "database" {
  config_path = "../database"
  mock_outputs = {
    host          = "mock.mock.us-central1.sql.goog"
    database_name = "calculator"
  }
  mock_outputs_allowed_terraform_commands = ["init", "validate"]
}

inputs = {
  database_host = dependency.database.outputs.host
  database_name = dependency.database.outputs.database_name
}
