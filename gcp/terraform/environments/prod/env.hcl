# PROD. Both environments declare the same names.
locals {
  env = "prod"

  # firestore: unit history; postgres: unit database. The environment has only the folder of its store.
  data_store = "postgres"

  # Bucket, secret and database; the keys and the Firestore history are always protected
  deletion_protection = true

  # Days that the files of the CSV ingestion are kept, as in the AWS version
  retention_days = { incoming = 30, processed = 90, rejected = 90, reports = 365 }
}
