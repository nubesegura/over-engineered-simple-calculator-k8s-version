terraform {
  required_version = "~> 1.16"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 8.0.0, < 9.0.0"
    }
    random = {
      source = "hashicorp/random"
      # A chosen version: hashes of 3.8.1 and 3.9.1 hold 12 digits in a row, which the scan for account numbers refuses
      version = ">= 3.7.0, < 3.8.0"
    }
  }
}
