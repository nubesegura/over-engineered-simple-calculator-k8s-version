# Offline: the provider is mocked, nothing is created.
mock_provider "google" {
  source = "../contracts/mocks"
}

variables {
  context         = "oecalc"
  region_code     = "uscentral1"
  region          = "us-central1"
  env_type        = "dev"
  project_number  = "123456789012"
  contract_bucket = "bckt-mock"
  data_store      = "firestore"
}

# Rotation and the protection of the keys on destroy are tested by the block; here, what this unit passes to it.
run "one_key_for_storage_and_secrets" {
  command = plan

  assert {
    condition     = module.keys.key_ring_name == "kr-uscentral1-oecalc-dev"
    error_message = "The name must match the condition of the deployment role."
  }

  assert {
    condition     = join(",", keys(local.agents)) == "secrets,storage"
    error_message = "Only the services that encrypt in this environment use the key."
  }
}

run "postgres_adds_the_database_service" {
  command = plan

  variables {
    data_store = "postgres"
  }

  assert {
    condition = local.agents == {
      secrets = "service-${var.project_number}@gcp-sa-secretmanager.iam.gserviceaccount.com"
      sql     = "service-${var.project_number}@gcp-sa-cloud-sql.iam.gserviceaccount.com"
      storage = "storage-agent@example.com"
    }
    error_message = "Accounts of the Google services that encrypt with the key."
  }
}

run "unknown_store_is_rejected" {
  command = plan

  variables {
    data_store = "dynamodb"
  }

  expect_failures = [var.data_store]
}
