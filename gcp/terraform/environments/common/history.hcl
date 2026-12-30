# Firestore history, only for an environment with data_store = "firestore". Kept when the calculator is removed.
terraform {
  source = "${get_repo_root()}/gcp/terraform//components/history"
}
