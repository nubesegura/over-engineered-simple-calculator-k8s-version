module "contracts" {
  source = "../contracts"

  bucket   = var.contract_bucket
  env_type = var.env_type
  context  = var.context
}

# Encrypted with a key managed by Google: a key of our own needs an access request to Google. The deletion policy of the
# provider refuses the removal, and the protection of the service refuses it from anywhere else.
resource "google_firestore_database" "this" {
  name                              = "fs-${var.region_code}-${var.context}-${var.part}-history-${var.env_type}"
  location_id                       = var.region
  type                              = "FIRESTORE_NATIVE"
  database_edition                  = "STANDARD"
  concurrency_mode                  = "OPTIMISTIC"
  delete_protection_state           = "DELETE_PROTECTION_ENABLED"
  point_in_time_recovery_enablement = "POINT_IN_TIME_RECOVERY_ENABLED"
  deletion_policy                   = "PREVENT"

  lifecycle {
    prevent_destroy = true
  }

  depends_on = [module.contracts]
}

# The history is only read by date, so the other fields need no index and each write costs less. The empty block removes
# the automatic ones.
resource "google_firestore_field" "not_indexed" {
  for_each = toset(["operation", "operand_a", "operand_b", "result", "correlation_id"])

  database   = google_firestore_database.this.name
  collection = "calculations"
  field      = each.key

  index_config {}
}
