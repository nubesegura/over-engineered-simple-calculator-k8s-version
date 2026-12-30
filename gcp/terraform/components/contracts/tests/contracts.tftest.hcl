# Offline: the provider is mocked, nothing is read.
mock_provider "google" {}

variables {
  bucket   = "bckt-mock"
  env_type = "dev"
  context  = "oecalc"
}

override_data {
  target = data.google_storage_bucket_object_content.contract["baseline"]
  values = { content = "{\"contractVersion\":\"1.7.0\",\"envType\":\"dev\",\"notificationChannel\":\"projects/mock/notificationChannels/1\",\"serviceAccounts\":{\"sa-oecalc-gke-calc\":{\"email\":\"calc@example.com\"}}}" }
}

override_data {
  target = data.google_storage_bucket_object_content.contract["platform"]
  values = { content = "{\"contractVersion\":\"1.0.0\",\"envType\":\"dev\",\"network\":{\"name\":\"vpc-mock\"},\"cluster\":{\"nodeServiceAccount\":\"nodes@example.com\",\"workloadPool\":\"mock.svc.id.goog\"}}" }
}

override_data {
  target = data.google_storage_bucket_object_content.application
  values = { content = "{\"context\":\"oecalc\",\"namespace\":\"calculator\"}" }
}

run "each_value_comes_from_its_document" {
  command = plan

  assert {
    condition = (
      data.google_storage_bucket_object_content.contract["baseline"].name == "baseline/contract.json" &&
      data.google_storage_bucket_object_content.contract["platform"].name == "platform/contract.json" &&
      data.google_storage_bucket_object_content.application.name == "platform/apps/calculator.json"
    )
    error_message = "The three documents of the contract bucket."
  }

  assert {
    condition = (
      output.service_accounts == { "sa-oecalc-gke-calc" = "calc@example.com" } &&
      output.notification_channel == "projects/mock/notificationChannels/1" &&
      output.network_name == "vpc-mock" &&
      output.service_networking_range_name == null &&
      output.workload_pool == "mock.svc.id.goog" &&
      output.node_service_account == "nodes@example.com" &&
      output.namespace == "calculator"
    )
    error_message = "Accounts and channel from the baseline, network, pool and nodes from the platform, namespace from its registration."
  }
}

run "unknown_major_version_of_the_baseline_stops" {
  command = plan

  override_data {
    target = data.google_storage_bucket_object_content.contract["baseline"]
    values = { content = "{\"contractVersion\":\"2.0.0\",\"envType\":\"dev\",\"notificationChannel\":\"x\",\"serviceAccounts\":{}}" }
  }

  expect_failures = [data.google_storage_bucket_object_content.contract["baseline"]]
}

run "unknown_major_version_of_the_platform_stops" {
  command = plan

  override_data {
    target = data.google_storage_bucket_object_content.contract["platform"]
    values = { content = "{\"contractVersion\":\"2.0.0\",\"envType\":\"dev\",\"network\":{\"name\":\"x\"},\"cluster\":{\"nodeServiceAccount\":\"nodes@example.com\",\"workloadPool\":\"x\"}}" }
  }

  expect_failures = [data.google_storage_bucket_object_content.contract["platform"]]
}

run "another_environment_stops" {
  command = plan

  variables {
    env_type = "prod"
  }

  expect_failures = [
    data.google_storage_bucket_object_content.contract["baseline"],
    data.google_storage_bucket_object_content.contract["platform"],
  ]
}

run "malformed_contract_stops" {
  command = plan

  override_data {
    target = data.google_storage_bucket_object_content.contract["baseline"]
    values = { content = "not json" }
  }

  expect_failures = [data.google_storage_bucket_object_content.contract["baseline"]]
}

run "another_registration_stops" {
  command = plan

  variables {
    context = "other"
  }

  expect_failures = [data.google_storage_bucket_object_content.application]
}
