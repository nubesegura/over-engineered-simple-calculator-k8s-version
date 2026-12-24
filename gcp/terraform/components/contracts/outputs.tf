output "service_accounts" {
  description = "E-mail of each account created by the baseline, by account name without the environment."
  value       = { for name, account in local.baseline.serviceAccounts : name => account.email }
}

output "notification_channel" {
  description = "Full name of the channel that receives the alerts."
  value       = local.baseline.notificationChannel
}

output "network_name" {
  description = "Name of the network of the environment."
  value       = local.platform.network.name
}

output "service_networking_range_name" {
  description = "Name of the address range of the managed data stores; null when the environment has none."
  value       = try(local.platform.network.serviceNetworkingRangeName, null)
}

output "workload_pool" {
  description = "Pool that gives Google identities to the Kubernetes accounts."
  value       = local.platform.cluster.workloadPool
}

output "node_service_account" {
  description = "E-mail of the account of the cluster nodes."
  value       = local.platform.cluster.nodeServiceAccount
}

output "namespace" {
  description = "Namespace of the calculator."
  value       = local.application.namespace
}
