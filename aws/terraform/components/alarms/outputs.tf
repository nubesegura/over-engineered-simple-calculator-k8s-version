output "alarm_names" {
  description = "Names of the application alarms."
  value       = concat(values(module.alarms.alarm_names), [aws_cloudwatch_metric_alarm.latency_p99.alarm_name])
}
