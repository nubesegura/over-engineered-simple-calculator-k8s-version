# Offline: the provider is mocked, nothing is created.
mock_provider "google" {
  source = "../contracts/mocks"
}

variables {
  context         = "oecalc"
  part            = "gke"
  region_code     = "uscentral1"
  region          = "us-central1"
  env_type        = "dev"
  contract_bucket = "bckt-mock"
}

run "protected_database" {
  command = plan

  assert {
    condition = (
      google_firestore_database.this.name == "fs-uscentral1-oecalc-gke-history-dev" &&
      google_firestore_database.this.location_id == "us-central1" &&
      google_firestore_database.this.type == "FIRESTORE_NATIVE"
    )
    error_message = "The name must match the condition of the roles of the baseline."
  }

  assert {
    condition = (
      google_firestore_database.this.delete_protection_state == "DELETE_PROTECTION_ENABLED" &&
      google_firestore_database.this.deletion_policy == "PREVENT" &&
      google_firestore_database.this.point_in_time_recovery_enablement == "POINT_IN_TIME_RECOVERY_ENABLED"
    )
    error_message = "The history is kept and can be recovered."
  }

  assert {
    condition     = length(google_firestore_database.this.cmek_config) == 0
    error_message = "Accepted exception: this database uses the default encryption of Google."
  }
}

run "only_the_date_is_indexed" {
  command = plan

  assert {
    condition = (
      join(",", keys(google_firestore_field.not_indexed)) == "correlation_id,operand_a,operand_b,operation,result" &&
      alltrue([for field in google_firestore_field.not_indexed : field.collection == "calculations" && length(field.index_config) == 1 && length(field.index_config[0].indexes) == 0])
    )
    error_message = "Every field but occurred_at is exempt from the automatic index."
  }
}
