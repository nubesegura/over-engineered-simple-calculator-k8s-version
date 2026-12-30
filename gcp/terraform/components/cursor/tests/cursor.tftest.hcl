# Offline: Google is mocked, nothing is created. The random provider is real, because mocks do not support ephemeral
# resources; it only computes a value on this machine.
mock_provider "google" {
  source = "../contracts/mocks"
}

variables {
  context             = "oecalc"
  part                = "gke"
  region              = "us-central1"
  env_type            = "dev"
  contract_bucket     = "bckt-mock"
  data_key_id         = "projects/mock/locations/us-central1/keyRings/mock/cryptoKeys/data"
  deletion_protection = false
}

# That the value is write-only and that the key encrypts the secret is tested by the block.
run "secret_of_the_history" {
  command = plan

  assert {
    condition     = output.secret_id == "sm-oecalc-gke-cursor-key-dev"
    error_message = "The name must match the condition of the deployment role and the pattern of the platform."
  }

  assert {
    condition     = local.readers == { history = "serviceAccount:history@example.com" }
    error_message = "The account of the history is the only reader."
  }
}

run "value_is_ephemeral" {
  command = plan

  assert {
    condition = (
      var.cursor_key_version == 1 &&
      strcontains(file("main.tf"), "ephemeral \"random_password\" \"cursor_key\"") &&
      length(regexall("resource \"random_", file("main.tf"))) == 0
    )
    error_message = "A normal random resource would keep the key in the state."
  }
}
