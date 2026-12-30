output "members" {
  description = "Kubernetes account that uses each Google account, by workload."
  value       = { for name, binding in google_service_account_iam_member.kubernetes : name => binding.member }
}
