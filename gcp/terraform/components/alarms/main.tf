module "contracts" {
  source = "../contracts"

  bucket   = var.contract_bucket
  env_type = var.env_type
  context  = var.context
}

locals {
  runbook   = "See docs/runbook-gcp.md."
  namespace = module.contracts.namespace

  common = {
    # allow_missing_metric: the metric does not exist until the first release
    pods-unavailable = {
      description = "A part of the calculator has had no available pod for 5 minutes. ${local.runbook}"
      severity    = "CRITICAL"
      promql = {
        query                = "max by (deployment) (kube_deployment_status_replicas_available{namespace=\"${local.namespace}\", deployment=~\"add|sub|mul|div|history|ingest\"}) < 1"
        duration_seconds     = 300
        allow_missing_metric = true
      }
    }

    # The entrance is shared: the name of the backend, which holds the namespace and the service, tells whose error it is
    load-balancer-5xx = {
      description = "The load balancer answered 5 or more errors of the server in 5 minutes. ${local.runbook}"
      metric = {
        filter                   = "resource.type = \"https_lb_rule\" AND metric.type = \"loadbalancing.googleapis.com/https/request_count\" AND metric.labels.response_code_class = 500"
        comparison               = "COMPARISON_GT"
        threshold                = 4
        alignment_period_seconds = 300
        per_series_aligner       = "ALIGN_DELTA"
        cross_series_reducer     = "REDUCE_SUM"
        group_by_fields          = ["resource.label.backend_target_name"]
      }
    }

    ingest-dead-letter = {
      description = "A CSV file failed in every attempt and its message waits in the dead-letter subscription, 14 days at most. ${local.runbook}"
      metric = {
        filter             = "resource.type = \"pubsub_subscription\" AND metric.type = \"pubsub.googleapis.com/subscription/num_undelivered_messages\" AND resource.labels.subscription_id = \"${var.dead_letter_subscription}\""
        comparison         = "COMPARISON_GT"
        threshold          = 0
        per_series_aligner = "ALIGN_MAX"
      }
    }

    ingest-delay = {
      description = "The oldest CSV message has waited more than 15 minutes: the worker may be down. ${local.runbook}"
      metric = {
        filter             = "resource.type = \"pubsub_subscription\" AND metric.type = \"pubsub.googleapis.com/subscription/oldest_unacked_message_age\" AND resource.labels.subscription_id = \"${var.subscription}\""
        comparison         = "COMPARISON_GT"
        threshold          = 900
        per_series_aligner = "ALIGN_MAX"
      }
    }

    internal-error = {
      description = "Internal error $${log.extracted_label.error_type} in $${log.extracted_label.service}; the log line has the request id. ${local.runbook}"
      log = {
        filter                    = "resource.type=\"k8s_container\" AND resource.labels.namespace_name=\"${local.namespace}\" AND jsonPayload.event=\"internal_error\""
        notification_rate_seconds = 300
        label_extractors = {
          error_type = "EXTRACT(jsonPayload.error_type)"
          service    = "EXTRACT(jsonPayload.service)"
        }
      }
    }
  }

  # A repeated calculation is refused as "already exists": that code is normal and is not here
  firestore = {
    firestore-errors = {
      description = "Firestore refused or failed 5 or more requests in 5 minutes. ${local.runbook}"
      metric = {
        filter                   = "resource.type = \"firestore.googleapis.com/Database\" AND metric.type = \"firestore.googleapis.com/api/request_count\" AND resource.labels.database_id = \"${coalesce(var.firestore_database, "none")}\" AND metric.labels.response_code = monitoring.regex.full_match(\"(?i)(unavailable|internal|deadline_exceeded|resource_exhausted|permission_denied|unauthenticated|unknown)\")"
        comparison               = "COMPARISON_GT"
        threshold                = 4
        alignment_period_seconds = 300
        per_series_aligner       = "ALIGN_DELTA"
        cross_series_reducer     = "REDUCE_SUM"
      }
    }
  }

  # name = [metric, comparison, threshold, seconds, severity, description]
  sql_rows = {
    database-cpu         = ["cpu/utilization", "COMPARISON_GT", 0.8, 900, "ERROR", "The CPU of the database has been over 80 % for 15 minutes."]
    database-disk        = ["disk/utilization", "COMPARISON_GT", 0.85, 300, "ERROR", "The disk of the database is over 85 %. It grows by itself: find out why it did not."]
    database-memory      = ["memory/utilization", "COMPARISON_GT", 0.9, 900, "ERROR", "The memory of the database has been over 90 % for 15 minutes."]
    database-connections = ["postgresql/num_backends", "COMPARISON_GT", 80, 300, "ERROR", "The database has more than 80 connections; 12 pods with 5 each use 60."]
    database-down        = ["up", "COMPARISON_LT", 1, 300, "CRITICAL", "The database has not answered for 5 minutes."]
  }

  postgres = { for name, row in local.sql_rows : name => {
    description = "${row[5]} ${local.runbook}"
    severity    = row[4]
    metric = {
      # The label is <project>:<instance>
      filter             = "resource.type = \"cloudsql_database\" AND metric.type = \"cloudsql.googleapis.com/database/${row[0]}\" AND resource.labels.database_id = ends_with(\":${coalesce(var.sql_instance, "none")}\")"
      comparison         = row[1]
      threshold          = row[2]
      duration_seconds   = row[3]
      per_series_aligner = row[1] == "COMPARISON_LT" ? "ALIGN_MIN" : "ALIGN_MEAN"
      # The connections come by database
      cross_series_reducer = name == "database-connections" ? "REDUCE_SUM" : null
    }
  } }
}

# Shared block, pinned to a release tag.
module "alerts" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/gcp/alert-policies?ref=v1.0.0"

  context               = var.context
  region_code           = var.region_code
  env_type              = var.env_type
  notification_channels = [module.contracts.notification_channel]
  user_labels           = var.labels

  alerts = merge(
    { for name, alert in local.common : "${var.part}-${name}" => alert },
    { for name, alert in local.firestore : "${var.part}-${name}" => alert if var.data_store == "firestore" },
    { for name, alert in local.postgres : "${var.part}-${name}" => alert if var.data_store == "postgres" },
  )
}
