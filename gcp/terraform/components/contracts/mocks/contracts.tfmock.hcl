# Contracts used by the offline tests of every unit. A mock gives one answer to every read, so this one holds the keys of
# the three documents; the test of this module gives each document its own.
mock_data "google_storage_bucket_object_content" {
  defaults = {
    content = "{\"contractVersion\":\"1.0.0\",\"envType\":\"dev\",\"notificationChannel\":\"projects/mock/notificationChannels/1\",\"serviceAccounts\":{\"sa-oecalc-gke-calc\":{\"email\":\"calc@example.com\"},\"sa-oecalc-gke-history\":{\"email\":\"history@example.com\"},\"sa-oecalc-gke-ingest\":{\"email\":\"ingest@example.com\"},\"sa-oecalc-gke-migrate\":{\"email\":\"migrate@example.com\"}},\"network\":{\"name\":\"vpc-mock\",\"serviceNetworkingRangeName\":\"ip-mock-services\"},\"cluster\":{\"nodeServiceAccount\":\"nodes@example.com\",\"workloadPool\":\"mock.svc.id.goog\"},\"context\":\"oecalc\",\"namespace\":\"calculator\"}"
  }
}

mock_data "google_storage_project_service_account" {
  defaults = {
    email_address = "storage-agent@example.com"
  }
}
