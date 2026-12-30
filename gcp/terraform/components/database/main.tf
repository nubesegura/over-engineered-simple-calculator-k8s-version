module "contracts" {
  source = "../contracts"

  bucket   = var.contract_bucket
  env_type = var.env_type
  context  = var.context
}

locals {
  network = "projects/${var.project_id}/global/networks/${module.contracts.network_name}"
  # The certificate of the instance carries this name, so the clients can check it
  dns_names = [for entry in google_sql_database_instance.this.dns_names : entry.name if entry.connection_type == "PRIVATE_SERVICES_ACCESS"]

  # Users that the migration expects to exist; it grants the rights on the table to the first three
  workloads = toset(["calc", "history", "ingest", "migrate"])
}

resource "google_sql_database_instance" "this" {
  name                = "sql-${var.region_code}-${var.context}-${var.part}-${var.env_type}"
  region              = var.region
  database_version    = "POSTGRES_17"
  encryption_key_name = var.data_key_id
  deletion_protection = var.deletion_protection

  settings {
    edition                     = "ENTERPRISE"
    tier                        = "db-custom-1-3840"
    availability_type           = "REGIONAL"
    disk_type                   = "PD_SSD"
    disk_size                   = 20
    disk_autoresize             = true
    deletion_protection_enabled = var.deletion_protection
    retain_backups_on_delete    = true
    user_labels                 = var.labels

    ip_configuration {
      ipv4_enabled       = false
      private_network    = local.network
      allocated_ip_range = module.contracts.service_networking_range_name
      ssl_mode           = "ENCRYPTED_ONLY"
      server_ca_mode     = "GOOGLE_MANAGED_CAS_CA"
    }

    backup_configuration {
      enabled                        = true
      location                       = var.region
      point_in_time_recovery_enabled = true
      transaction_log_retention_days = 7

      backup_retention_settings {
        retained_backups = 15
      }
    }

    # Sunday 07:00 UTC, inside the window of the cluster; two weeks after the notice
    maintenance_window {
      day          = 7
      hour         = 7
      update_track = "stable"
    }

    # Without it no account can sign in: there are no passwords
    database_flags {
      name  = "cloudsql.iam_authentication"
      value = "on"
    }
  }

  lifecycle {
    # The disk grows by itself
    ignore_changes = [settings[0].disk_size]

    precondition {
      condition     = module.contracts.service_networking_range_name != null
      error_message = "The platform publishes no address range for managed data stores in this environment."
    }
    postcondition {
      condition     = length([for entry in self.dns_names : entry if entry.connection_type == "PRIVATE_SERVICES_ACCESS"]) == 1
      error_message = "The instance must have one name for its private address."
    }
  }
}

resource "google_sql_database" "this" {
  name            = "calculator"
  instance        = google_sql_database_instance.this.name
  deletion_policy = "ABANDON" # it goes with the instance
}

# They sign in with a token of their Google account, never with a password. PostgreSQL refuses to delete a user that owns
# tables, so they go with the instance too.
resource "google_sql_user" "workload" {
  for_each = local.workloads

  instance        = google_sql_database_instance.this.name
  name            = trimsuffix(module.contracts.service_accounts["sa-${var.context}-${var.part}-${each.key}"], ".gserviceaccount.com")
  type            = "CLOUD_IAM_SERVICE_ACCOUNT"
  database_roles  = each.key == "migrate" ? ["cloudsqlsuperuser"] : null
  deletion_policy = "ABANDON"
}

# Only this name, only inside the network
resource "google_dns_managed_zone" "this" {
  name        = "dnsz-${var.region_code}-${var.context}-${var.part}-database-${var.env_type}"
  description = "Private address of the database of the calculator"
  dns_name    = "${trimsuffix(one(local.dns_names), ".")}." # Cloud DNS needs the final dot; the instance may not give it
  visibility  = "private"

  private_visibility_config {
    networks {
      network_url = local.network
    }
  }
}

resource "google_dns_record_set" "this" {
  managed_zone = google_dns_managed_zone.this.name
  name         = google_dns_managed_zone.this.dns_name
  type         = "A"
  ttl          = 300
  rrdatas      = [google_sql_database_instance.this.private_ip_address]
}
