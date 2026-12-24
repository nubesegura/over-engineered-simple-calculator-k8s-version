# DEV: ephemeral and cheap. Both environments declare the same names.
locals {
  env = "dev"

  # firestore: unit history; postgres: unit database. The environment has only the folder of its store.
  data_store = "firestore"

  # Bucket, secret and database; the keys and the Firestore history are always protected
  deletion_protection = false

  # Days that the files of the CSV ingestion are kept, as in the AWS version
  retention_days = { incoming = 30, processed = 30, rejected = 30, reports = 30 }
}
