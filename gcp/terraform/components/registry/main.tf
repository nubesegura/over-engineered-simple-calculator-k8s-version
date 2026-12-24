module "contracts" {
  source = "../contracts"

  bucket   = var.contract_bucket
  env_type = var.env_type
  context  = var.context
}

locals {
  repository = "ar-${var.region_code}-${var.context}-${var.part}-${var.env_type}"
}

# The scan needs the service containerscanning.googleapis.com, which the baseline enables.
resource "google_artifact_registry_repository" "this" {
  repository_id = local.repository
  location      = var.region
  format        = "DOCKER"
  description   = "Images of the calculator"

  docker_config {
    immutable_tags = true
  }

  vulnerability_scanning_config {
    enablement_config = "INHERITED"
  }

  # An immutable tag also protects its image from the cleanup: only versions without a tag are deleted.
  cleanup_policies {
    id     = "keep-last-10"
    action = "KEEP"
    most_recent_versions {
      keep_count = 10
    }
  }

  cleanup_policies {
    id     = "delete-older"
    action = "DELETE"
    condition {
      older_than = "2592000s"
    }
  }

  depends_on = [module.contracts]
}

# The nodes download the image, not the pods, and the baseline gives their account no right on any repository
resource "google_artifact_registry_repository_iam_member" "nodes" {
  location   = google_artifact_registry_repository.this.location
  repository = google_artifact_registry_repository.this.repository_id
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:${module.contracts.node_service_account}"
}
