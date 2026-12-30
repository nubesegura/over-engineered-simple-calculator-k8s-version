# The application alarms.
locals {
  # Mocks in a plan only when the caller asks (review-only, local previews): a deploy never plans with them.
  mock_commands = get_env("TG_ALLOW_MOCKS", "false") == "true" ? ["init", "validate", "plan", "show"] : ["init", "validate"]
  env_vars      = read_terragrunt_config(find_in_parent_folders("env.hcl"))

  # Dimensions of the load balancer of the application, written by scripts/discover_targets.py after the release.
  # Without them (review-only, destroy) placeholders of a valid format are used; a deploy stops.
  placeholders = (
    contains(["init", "validate", "output", "show", "destroy", "state"], get_terraform_command()) ||
    contains(get_terraform_cli_args(), "-destroy") || get_env("TG_DESTROY", "false") == "true" ||
    (get_env("TG_ALLOW_MOCKS", "false") == "true" && get_terraform_command() == "plan")
  )
  found = {
    for name in ["LoadBalancerDimension", "TargetGroupAdd", "TargetGroupSub", "TargetGroupMul", "TargetGroupDiv", "TargetGroupHistory"] :
    name => get_env("CFN_PARAM_${name}", "")
  }
  dimensions = {
    for name, value in local.found : name => (
      value != "" ? value :
      local.placeholders ? "${name == "LoadBalancerDimension" ? "app" : "targetgroup"}/placeholder/0000000000000000" :
      tonumber("the alarm dimension ${name} is empty: run scripts/discover_targets.py first")
    )
  }
}

terraform {
  source = "${get_repo_root()}/aws/terraform//components/alarms"
}

dependency "security" {
  config_path = "../security"
  mock_outputs = {
    alerts_topic_arn = "arn:aws:sns:us-east-2:111122223333:sns-mock"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
}

dependency "database" {
  config_path = "../database"
  enabled     = local.env_vars.locals.data_store == "postgres"
  mock_outputs = {
    identifier = "rds-mock"
    proxy_name = "rdsp-mock"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
}

dependency "storage" {
  config_path = "../storage"
  mock_outputs = {
    ingest_queue_name      = "sqs-mock"
    dead_letter_queue_name = "sqs-mock-dlq"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
}

dependency "history" {
  config_path = "../history"
  enabled     = local.env_vars.locals.data_store == "dynamodb"
  mock_outputs = {
    table_name = "tb-mock"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
}

inputs = {
  data_store                    = local.env_vars.locals.data_store
  latency_p99_seconds_threshold = tonumber(local.env_vars.locals.parameters.LatencyP99SecondsThreshold)
  latency_low_sample_rule       = local.env_vars.locals.parameters.LatencyLowSampleRule
  history_table_name            = try(dependency.history.outputs.table_name, "")

  alb_5xx_threshold                      = tonumber(local.env_vars.locals.parameters.Alb5xxThreshold)
  rds_free_storage_bytes_threshold       = tonumber(local.env_vars.locals.parameters.RdsFreeStorageBytesThreshold)
  rds_connections_threshold              = tonumber(local.env_vars.locals.parameters.RdsConnectionsThreshold)
  rds_cpu_percent_threshold              = tonumber(local.env_vars.locals.parameters.RdsCpuPercentThreshold)
  rds_freeable_memory_bytes_threshold    = tonumber(local.env_vars.locals.parameters.RdsFreeableMemoryBytesThreshold)
  queue_oldest_message_seconds_threshold = tonumber(local.env_vars.locals.parameters.QueueOldestMessageSecondsThreshold)

  load_balancer_dimension = local.dimensions.LoadBalancerDimension
  target_group_dimensions = {
    add     = local.dimensions.TargetGroupAdd
    sub     = local.dimensions.TargetGroupSub
    mul     = local.dimensions.TargetGroupMul
    div     = local.dimensions.TargetGroupDiv
    history = local.dimensions.TargetGroupHistory
  }

  alerts_topic_arn       = dependency.security.outputs.alerts_topic_arn
  instance_identifier    = try(dependency.database.outputs.identifier, "")
  proxy_name             = try(dependency.database.outputs.proxy_name, "")
  ingest_queue_name      = dependency.storage.outputs.ingest_queue_name
  dead_letter_queue_name = dependency.storage.outputs.dead_letter_queue_name
}
