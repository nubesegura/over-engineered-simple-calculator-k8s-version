output "data_key_id" {
  description = "Full id of the key that encrypts the data of the calculator; the services may already use it."
  value       = module.keys.key_ids["data"]
}
