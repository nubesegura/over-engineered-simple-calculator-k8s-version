# Offline: the provider is mocked, nothing is created.
mock_provider "google" {
  source = "../contracts/mocks"
}

variables {
  context               = "oecalc"
  part                  = "gke"
  env_type              = "dev"
  project_id            = "mock"
  contract_bucket       = "bckt-mock"
  data_store            = "firestore"
  image_repository      = "us-central1-docker.pkg.dev/mock/ar-mock/calculator"
  allowed_origin        = "https://calculator.example.com"
  cognito_user_pool_id  = "us-east-2_AbCdEfGh1"
  cognito_app_client_id = "exampleclientid1234567"
  cursor_secret_id      = "sm-mock"
  ingest_subscription   = "sub-mock"
  ingest_bucket         = "bckt-mock-ingest"
  firestore_database    = "fs-mock"
}

run "firestore" {
  command = plan

  assert {
    condition = (
      google_storage_bucket_object.this.bucket == "bckt-mock" &&
      google_storage_bucket_object.this.name == "apps/calculator/gitops-values.json"
    )
    error_message = "The only object that this version may write."
  }

  assert {
    condition = jsondecode(google_storage_bucket_object.this.content) == {
      "image.repository"              = "us-central1-docker.pkg.dev/mock/ar-mock/calculator"
      "app.projectId"                 = "mock"
      "app.dataStore"                 = "firestore"
      "app.allowedOrigin"             = "https://calculator.example.com"
      "app.firestoreDatabase"         = "fs-mock"
      "auth.userPoolId"               = "us-east-2_AbCdEfGh1"
      "auth.appClientId"              = "exampleclientid1234567"
      "cursor.secretId"               = "sm-mock"
      "ingest.subscription"           = "sub-mock"
      "ingest.bucketName"             = "bckt-mock-ingest"
      "serviceAccounts.calc.email"    = "calc@example.com"
      "serviceAccounts.history.email" = "history@example.com"
      "serviceAccounts.ingest.email"  = "ingest@example.com"
    }
    error_message = "Exact keys; the platform refuses a missing or an unknown one."
  }
}

run "postgres" {
  command = plan

  variables {
    data_store         = "postgres"
    firestore_database = null
    database_host      = "abc.def.us-central1.sql.goog"
    database_name      = "calculator"
  }

  assert {
    condition = join(" ", keys(output.values)) == join(" ", [
      "app.allowedOrigin", "app.dataStore", "app.dbHost", "app.dbName", "app.projectId", "auth.appClientId", "auth.userPoolId",
      "cursor.secretId", "image.repository", "ingest.bucketName", "ingest.subscription", "serviceAccounts.calc.email",
      "serviceAccounts.history.email", "serviceAccounts.ingest.email", "serviceAccounts.migrate.email",
    ])
    error_message = "The database and the account of the migration replace the Firestore name."
  }
}

run "missing_value_stops" {
  command = plan

  variables {
    firestore_database = null
  }

  expect_failures = [google_storage_bucket_object.this]
}

run "wrong_page_and_users_are_rejected" {
  command = plan

  variables {
    allowed_origin        = "*"
    cognito_user_pool_id  = ""
    cognito_app_client_id = ""
  }

  expect_failures = [var.allowed_origin, var.cognito_user_pool_id, var.cognito_app_client_id]
}
