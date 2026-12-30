output "image_repository" {
  description = "Repository of the image, without tag or digest. It waits for the right of the nodes to download it."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.this.repository_id}/calculator"

  depends_on = [google_artifact_registry_repository_iam_member.nodes]
}
