include "root" {
  path = find_in_parent_folders("root.hcl")
}

include "common" {
  path = "${dirname(find_in_parent_folders("root.hcl"))}/common/alarms.hcl"
}

# The mocked outputs only serve offline validation: a preview never uses them.
dependency "history" {
  config_path = "../history"
  mock_outputs = {
    database_name = "fs-mock"
  }
  mock_outputs_allowed_terraform_commands = ["init", "validate"]
}

inputs = {
  firestore_database = dependency.history.outputs.database_name
}
