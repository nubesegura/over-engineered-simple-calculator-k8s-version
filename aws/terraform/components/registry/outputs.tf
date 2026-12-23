output "repository_url" {
  description = "URL of the repository, the image reference without the tag."
  value       = module.repository.repository_url
}

output "repository_name" {
  description = "Name of the repository."
  value       = module.repository.repository_name
}
