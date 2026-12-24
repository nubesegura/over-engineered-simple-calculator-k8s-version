# Offline: the provider is mocked, nothing is created.
mock_provider "google" {
  source = "../contracts/mocks"
}

variables {
  context                  = "oecalc"
  part                     = "gke"
  region_code              = "uscentral1"
  env_type                 = "dev"
  contract_bucket          = "bckt-mock"
  labels                   = { env-type = "dev" }
  data_store               = "firestore"
  subscription             = "sub-mock"
  dead_letter_subscription = "sub-mock-dlq"
  firestore_database       = "fs-mock"
}

run "firestore" {
  command = plan

  assert {
    condition = output.policy_names == { for name in [
      "firestore-errors", "ingest-dead-letter", "ingest-delay", "internal-error", "load-balancer-5xx", "pods-unavailable",
    ] : "gke-${name}" => "alrm-uscentral1-oecalc-gke-${name}-dev" }
    error_message = "The five alerts of every environment and the one of Firestore."
  }

  assert {
    condition     = strcontains(local.firestore["firestore-errors"].metric.filter, "database_id = \"fs-mock\"") && !strcontains(local.firestore["firestore-errors"].metric.filter, "already_exists")
    error_message = "Only this database, and a repeated calculation is not an error."
  }
}

run "postgres" {
  command = plan

  variables {
    data_store         = "postgres"
    firestore_database = null
    sql_instance       = "sql-mock"
  }

  assert {
    condition = join(" ", keys(output.policy_names)) == join(" ", [
      "gke-database-connections", "gke-database-cpu", "gke-database-disk", "gke-database-down", "gke-database-memory",
      "gke-ingest-dead-letter", "gke-ingest-delay", "gke-internal-error", "gke-load-balancer-5xx", "gke-pods-unavailable",
    ])
    error_message = "The five alerts of every environment and the five of the database."
  }

  assert {
    condition     = alltrue([for alert in local.postgres : strcontains(alert.metric.filter, "ends_with(\":sql-mock\")")])
    error_message = "Only this instance."
  }
}

run "conditions" {
  command = plan

  assert {
    condition = (
      local.common["internal-error"].log.label_extractors.error_type == "EXTRACT(jsonPayload.error_type)" &&
      local.common["internal-error"].log.label_extractors.service == "EXTRACT(jsonPayload.service)" &&
      strcontains(local.common["internal-error"].description, "$${log.extracted_label.error_type}") &&
      strcontains(local.common["internal-error"].description, "$${log.extracted_label.service}")
    )
    error_message = "The e-mail says which error it was and in which service."
  }

  assert {
    condition = (
      local.common["internal-error"].log.notification_rate_seconds == 300 &&
      strcontains(local.common["internal-error"].log.filter, "jsonPayload.event=\"internal_error\"") &&
      strcontains(local.common["internal-error"].log.filter, "namespace_name=\"calculator\"")
    )
    error_message = "One notice every 5 minutes at most, for the event that the application writes."
  }

  assert {
    condition = (
      strcontains(local.common["ingest-dead-letter"].metric.filter, "\"sub-mock-dlq\"") && local.common["ingest-dead-letter"].metric.threshold == 0 &&
      strcontains(local.common["ingest-delay"].metric.filter, "\"sub-mock\"") && local.common["ingest-delay"].metric.threshold == 900
    )
    error_message = "Any dead-letter message, and a message older than 15 minutes."
  }

  assert {
    condition     = module.contracts.notification_channel == "projects/mock/notificationChannels/1"
    error_message = "The only channel is the one of the baseline."
  }
}
