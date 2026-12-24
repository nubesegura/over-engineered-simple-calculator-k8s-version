-- Google Cloud grants. The database users sign in with their service account and already exist
-- (the infrastructure creates them), so there is no group role and no password. Run by every
-- migration job: repeating a grant changes nothing. The names are filled in as quoted identifiers.
GRANT USAGE ON SCHEMA public TO {calc}, {history}, {ingest};
GRANT SELECT, INSERT ON calculations TO {calc}, {ingest};
GRANT SELECT ON calculations TO {history};
