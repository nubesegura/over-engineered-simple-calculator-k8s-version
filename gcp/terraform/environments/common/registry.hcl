# Image repository.
terraform {
  source = "${get_repo_root()}/gcp/terraform//components/registry"
}
