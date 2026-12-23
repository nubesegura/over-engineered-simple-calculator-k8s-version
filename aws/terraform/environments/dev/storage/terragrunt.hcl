include "root" {
  path = find_in_parent_folders("root.hcl")
}

include "common" {
  path = "${dirname(find_in_parent_folders("root.hcl"))}/common/storage.hcl"
}

# Days that the files of each prefix are kept in dev (the dev bucket of storage.yaml).
inputs = {
  processed_retention_days = 30
  rejected_retention_days  = 30
  reports_retention_days   = 30
}
