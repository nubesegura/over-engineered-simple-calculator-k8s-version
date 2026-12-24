# Offline: the provider is mocked, nothing is created.
mock_provider "google" {
  source = "../contracts/mocks"
}

variables {
  context         = "oecalc"
  part            = "gke"
  env_type        = "dev"
  project_id      = "mock"
  contract_bucket = "bckt-mock"
  data_store      = "firestore"
}

run "firestore_has_three_workloads" {
  command = plan

  assert {
    condition = output.members == {
      calc    = "serviceAccount:mock.svc.id.goog[calculator/calc]"
      history = "serviceAccount:mock.svc.id.goog[calculator/history]"
      ingest  = "serviceAccount:mock.svc.id.goog[calculator/ingest]"
    }
    error_message = "One Kubernetes account for each Google account, only in the namespace of the calculator."
  }

  assert {
    condition = (
      alltrue([for binding in google_service_account_iam_member.kubernetes : binding.role == "roles/iam.workloadIdentityUser"]) &&
      google_service_account_iam_member.kubernetes["calc"].service_account_id == "projects/mock/serviceAccounts/calc@example.com"
    )
    error_message = "The only role of this unit, on the account that the baseline created."
  }
}

run "postgres_adds_the_migration" {
  command = plan

  variables {
    data_store = "postgres"
  }

  assert {
    condition = (
      join(",", keys(output.members)) == "calc,history,ingest,migrate" &&
      output.members["migrate"] == "serviceAccount:mock.svc.id.goog[calculator/migrate]"
    )
    error_message = "The migration has its own account."
  }
}

# The baseline owns the accounts, the custom roles and the policy of the project. No key can exist.
run "no_unit_creates_identities" {
  command = plan

  assert {
    condition = length(output.members) > 0 && length(fileset("..", "*/main.tf")) >= 10 && length(flatten([for path in fileset("..", "*/*.tf") : regexall(
      "resource \"google_(?:service_account|service_account_key|project_iam_[a-z_]+)\"", file("../${path}")
    )])) == 0
    error_message = "A unit creates an account, a key, a custom role or a role on the project."
  }
}
