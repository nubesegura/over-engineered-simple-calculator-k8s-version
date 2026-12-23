output "alarm_names" {
  description = "Names of the application alarms."
  value       = values(module.alarms.alarm_names)
}
