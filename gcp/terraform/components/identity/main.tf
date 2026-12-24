module "contracts" {
  source = "../contracts"

  bucket   = var.contract_bucket
  env_type = var.env_type
  context  = var.context
}

locals {
  # Kubernetes account = last part of the name of its Google account
  workloads = concat(["calc", "history", "ingest"], var.data_store == "postgres" ? ["migrate"] : [])
}

# The accounts, the custom roles and the roles on the project belong to the baseline. The right on each secret,
# subscription and bucket is in the unit that creates it.
resource "google_service_account_iam_member" "kubernetes" {
  for_each = toset(local.workloads)

  service_account_id = "projects/${var.project_id}/serviceAccounts/${module.contracts.service_accounts["sa-${var.context}-${var.part}-${each.key}"]}"
  role               = "roles/iam.workloadIdentityUser"
  member             = "serviceAccount:${module.contracts.workload_pool}[${module.contracts.namespace}/${each.key}]"
}
