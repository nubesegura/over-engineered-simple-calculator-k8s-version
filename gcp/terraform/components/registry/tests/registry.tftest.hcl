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
  project_id      = "mock"
  contract_bucket = "bckt-mock"
}

run "repository" {
  command = plan

  assert {
    condition = (
      google_artifact_registry_repository.this.repository_id == "ar-uscentral1-oecalc-gke-dev" &&
      google_artifact_registry_repository.this.format == "DOCKER" &&
      output.image_repository == "us-central1-docker.pkg.dev/mock/ar-uscentral1-oecalc-gke-dev/calculator"
    )
    error_message = "The platform only accepts images of this repository."
  }

  assert {
    condition = (
      google_artifact_registry_repository.this.docker_config[0].immutable_tags &&
      google_artifact_registry_repository.this.vulnerability_scanning_config[0].enablement_config == "INHERITED"
    )
    error_message = "Tags cannot be moved and the images are scanned."
  }

  assert {
    condition = (
      one([for policy in google_artifact_registry_repository.this.cleanup_policies : policy.most_recent_versions[0].keep_count if policy.action == "KEEP"]) == 10 &&
      one([for policy in google_artifact_registry_repository.this.cleanup_policies : policy.condition[0].older_than if policy.action == "DELETE"]) == "2592000s"
    )
    error_message = "The last 10 versions are kept; a rule to keep deletes nothing by itself."
  }
}

run "nodes_can_download_the_image" {
  command = plan

  assert {
    condition = (
      google_artifact_registry_repository_iam_member.nodes.repository == "ar-uscentral1-oecalc-gke-dev" &&
      google_artifact_registry_repository_iam_member.nodes.location == "us-central1" &&
      google_artifact_registry_repository_iam_member.nodes.role == "roles/artifactregistry.reader" &&
      google_artifact_registry_repository_iam_member.nodes.member == "serviceAccount:nodes@example.com"
    )
    error_message = "Without this right no pod starts."
  }

  # A plan does not show the order, so the text is checked
  assert {
    condition     = output.image_repository != "" && strcontains(file("outputs.tf"), "depends_on = [google_artifact_registry_repository_iam_member.nodes]")
    error_message = "The address of the image must wait for the right of the nodes."
  }
}
