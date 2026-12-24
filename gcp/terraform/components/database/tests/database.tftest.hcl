# Offline: the provider is mocked, nothing is created.
mock_provider "google" {
  source = "../contracts/mocks"
}

variables {
  context             = "oecalc"
  part                = "gke"
  region_code         = "uscentral1"
  region              = "us-central1"
  env_type            = "prod"
  project_id          = "mock"
  contract_bucket     = "bckt-mock"
  data_key_id         = "projects/mock/locations/us-central1/keyRings/mock/cryptoKeys/data"
  labels              = { env-type = "prod" }
  deletion_protection = true
}

override_data {
  target = module.contracts.data.google_storage_bucket_object_content.contract["baseline"]
  values = {
    content = jsonencode({
      contractVersion     = "1.0.0"
      envType             = "prod"
      notificationChannel = "projects/mock/notificationChannels/1"
      serviceAccounts     = { for name in ["calc", "history", "ingest", "migrate"] : "sa-oecalc-gke-${name}" => { email = "${name}@mock.iam.gserviceaccount.com" } }
    })
  }
}

override_data {
  target = module.contracts.data.google_storage_bucket_object_content.contract["platform"]
  values = { content = "{\"contractVersion\":\"1.0.0\",\"envType\":\"prod\",\"network\":{\"name\":\"vpc-mock\",\"serviceNetworkingRangeName\":\"ip-mock-services\"},\"cluster\":{\"nodeServiceAccount\":\"nodes@example.com\",\"workloadPool\":\"mock.svc.id.goog\"}}" }
}

override_resource {
  target          = google_sql_database_instance.this
  override_during = plan
  values = {
    private_ip_address = "10.71.16.3"
    dns_names          = [{ name = "abc.def.us-central1.sql.goog.", connection_type = "PRIVATE_SERVICES_ACCESS", dns_scope = "INSTANCE" }]
  }
}

run "private_and_encrypted" {
  command = plan

  assert {
    condition = (
      google_sql_database_instance.this.name == "sql-uscentral1-oecalc-gke-prod" &&
      google_sql_database_instance.this.database_version == "POSTGRES_17" &&
      google_sql_database_instance.this.settings[0].edition == "ENTERPRISE" &&
      google_sql_database_instance.this.settings[0].tier == "db-custom-1-3840" &&
      google_sql_database_instance.this.encryption_key_name == var.data_key_id
    )
    error_message = "Name that the roles of the baseline expect, explicit edition and own key."
  }

  assert {
    condition = (
      !google_sql_database_instance.this.settings[0].ip_configuration[0].ipv4_enabled &&
      google_sql_database_instance.this.settings[0].ip_configuration[0].private_network == "projects/mock/global/networks/vpc-mock" &&
      google_sql_database_instance.this.settings[0].ip_configuration[0].allocated_ip_range == "ip-mock-services" &&
      google_sql_database_instance.this.settings[0].ip_configuration[0].ssl_mode == "ENCRYPTED_ONLY" &&
      google_sql_database_instance.this.settings[0].ip_configuration[0].server_ca_mode == "GOOGLE_MANAGED_CAS_CA"
    )
    error_message = "Private address only, always encrypted, with the certificate that carries the name of the instance."
  }

  assert {
    condition     = google_sql_database_instance.this.settings[0].database_flags == toset([{ name = "cloudsql.iam_authentication", value = "on" }])
    error_message = "Without this flag no account can sign in."
  }

  assert {
    condition = (
      google_sql_database_instance.this.settings[0].availability_type == "REGIONAL" &&
      google_sql_database_instance.this.settings[0].backup_configuration[0].enabled &&
      google_sql_database_instance.this.settings[0].backup_configuration[0].point_in_time_recovery_enabled &&
      google_sql_database_instance.this.settings[0].backup_configuration[0].transaction_log_retention_days == 7 &&
      google_sql_database_instance.this.settings[0].backup_configuration[0].backup_retention_settings[0].retained_backups == 15 &&
      google_sql_database_instance.this.deletion_protection &&
      google_sql_database_instance.this.settings[0].deletion_protection_enabled
    )
    error_message = "Two zones, 15 backups, 7 days of recovery and protection against deletion."
  }
}

run "users_without_a_password" {
  command = plan

  assert {
    condition = { for name, user in google_sql_user.workload : name => user.name } == {
      calc    = "calc@${var.project_id}.iam"
      history = "history@${var.project_id}.iam"
      ingest  = "ingest@${var.project_id}.iam"
      migrate = "migrate@${var.project_id}.iam"
    }
    error_message = "The four users exist before the migration, with the name that the pods use to sign in."
  }

  assert {
    condition = (
      google_sql_database_instance.this.root_password == null &&
      alltrue([for user in google_sql_user.workload : user.type == "CLOUD_IAM_SERVICE_ACCOUNT" && user.password == null])
    )
    error_message = "No password anywhere."
  }

  assert {
    condition = (
      google_sql_user.workload["migrate"].database_roles == tolist(["cloudsqlsuperuser"]) &&
      alltrue([for name in ["calc", "history", "ingest"] : google_sql_user.workload[name].database_roles == null])
    )
    error_message = "Only the migration administers the database."
  }
}

run "name_of_the_certificate_resolves_inside_the_network" {
  command = plan

  assert {
    condition = (
      google_dns_managed_zone.this.dns_name == "abc.def.us-central1.sql.goog." &&
      google_dns_managed_zone.this.visibility == "private" &&
      one(google_dns_managed_zone.this.private_visibility_config[0].networks).network_url == "projects/mock/global/networks/vpc-mock" &&
      google_dns_record_set.this.rrdatas == tolist(["10.71.16.3"]) &&
      output.host == "abc.def.us-central1.sql.goog" &&
      output.database_name == "calculator"
    )
    error_message = "A private zone with only the name of the instance; the published host has no final dot."
  }
}

run "name_without_the_final_dot" {
  command = plan

  override_resource {
    target          = google_sql_database_instance.this
    override_during = plan
    values = {
      private_ip_address = "10.71.16.3"
      dns_names          = [{ name = "abc.def.us-central1.sql.goog", connection_type = "PRIVATE_SERVICES_ACCESS", dns_scope = "INSTANCE" }]
    }
  }

  assert {
    condition = (
      google_dns_managed_zone.this.dns_name == "abc.def.us-central1.sql.goog." &&
      google_dns_record_set.this.name == "abc.def.us-central1.sql.goog." &&
      output.host == "abc.def.us-central1.sql.goog"
    )
    error_message = "The zone and the record always end with a dot; the published host never does."
  }
}

run "maintenance_outside_working_hours" {
  command = plan

  assert {
    condition = (
      google_sql_database_instance.this.settings[0].maintenance_window[0].day == 7 &&
      google_sql_database_instance.this.settings[0].maintenance_window[0].hour == 7 &&
      google_sql_database_instance.this.settings[0].maintenance_window[0].update_track == "stable"
    )
    error_message = "Without a window, Google chooses when the database restarts."
  }
}

run "network_without_a_range_stops" {
  command = plan

  override_data {
    target = module.contracts.data.google_storage_bucket_object_content.contract["platform"]
    values = { content = "{\"contractVersion\":\"1.0.0\",\"envType\":\"prod\",\"network\":{\"name\":\"vpc-mock\"},\"cluster\":{\"nodeServiceAccount\":\"nodes@example.com\",\"workloadPool\":\"mock.svc.id.goog\"}}" }
  }

  expect_failures = [google_sql_database_instance.this]
}
