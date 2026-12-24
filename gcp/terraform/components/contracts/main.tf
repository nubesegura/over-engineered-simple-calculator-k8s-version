# Local module, not a unit: reads the values published by the baseline and the platform and stops the run when they are
# not for us.
locals {
  versioned = { baseline = "baseline/contract.json", platform = "platform/contract.json" }
}

data "google_storage_bucket_object_content" "contract" {
  for_each = local.versioned

  bucket = var.bucket
  name   = each.value

  lifecycle {
    postcondition {
      condition     = try(split(".", jsondecode(self.content).contractVersion)[0], "") == "1"
      error_message = "The ${each.key} contract is missing or its major version is not 1."
    }
    postcondition {
      condition     = try(jsondecode(self.content).envType, "") == var.env_type
      error_message = "The ${each.key} contract belongs to another environment."
    }
  }
}

# Published next to the platform contract, in the same run and with the same version
data "google_storage_bucket_object_content" "application" {
  bucket = var.bucket
  name   = "platform/apps/calculator.json"

  lifecycle {
    postcondition {
      condition     = try(jsondecode(self.content).context, "") == var.context
      error_message = "The document of the application is missing or was registered with another context."
    }
  }
}

locals {
  baseline    = jsondecode(data.google_storage_bucket_object_content.contract["baseline"].content)
  platform    = jsondecode(data.google_storage_bucket_object_content.contract["platform"].content)
  application = jsondecode(data.google_storage_bucket_object_content.application.content)
}
