#!/usr/bin/env bash
# Signs a GitHub job in to Google Cloud without a key: Google exchanges the identity token of the job for a short-lived
# credential of the deployment account. gcloud and Terraform read the same file, which lives as long as the runner.
# Usage: bash gcp/scripts/session.sh   Environment: GCP_WIF_PROVIDER (full name), SERVICE_ACCOUNT (e-mail)
set -euo pipefail

[[ "${GCP_WIF_PROVIDER:-}" =~ ^projects/[0-9]+/locations/global/workloadIdentityPools/[a-z0-9-]+/providers/[a-z0-9-]+$ ]] ||
  { echo "::error::GCP_WIF_PROVIDER must be the full name of the provider" >&2; exit 1; }
[[ -n "${ACTIONS_ID_TOKEN_REQUEST_URL:-}" && -n "${ACTIONS_ID_TOKEN_REQUEST_TOKEN:-}" ]] ||
  { echo "::error::the job needs the permission id-token: write" >&2; exit 1; }
: "${SERVICE_ACCOUNT:?}"

umask 077
file="${RUNNER_TEMP:?}/google-session.json"
jq -n '{
  type: "external_account",
  audience: "//iam.googleapis.com/\(env.GCP_WIF_PROVIDER)",
  subject_token_type: "urn:ietf:params:oauth:token-type:jwt",
  token_url: "https://sts.googleapis.com/v1/token",
  service_account_impersonation_url:
    "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/\(env.SERVICE_ACCOUNT):generateAccessToken",
  credential_source: {
    url: (env.ACTIONS_ID_TOKEN_REQUEST_URL + "&audience=" + ("https://iam.googleapis.com/\(env.GCP_WIF_PROVIDER)" | @uri)),
    headers: { Authorization: "Bearer \(env.ACTIONS_ID_TOKEN_REQUEST_TOKEN)" },
    format: { type: "json", subject_token_field_name: "value" }
  }
}' >"$file"
gcloud auth login --cred-file="$file" --quiet
echo "GOOGLE_APPLICATION_CREDENTIALS=$file" >>"${GITHUB_ENV:?}"
