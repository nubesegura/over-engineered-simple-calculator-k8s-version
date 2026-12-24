#!/usr/bin/env bash
# Lists, by name, what is left after a removal and what is kept on purpose, following gcp/scripts/leftovers.conf.
# Read-only. Needs a signed-in session and GCP_PROJECT_ID.
# Usage: bash gcp/scripts/leftovers.sh   exit 1 when something is left or could not be checked
set -euo pipefail

export CLOUDSDK_CORE_DISABLE_PROMPTS=1 CLOUDSDK_CORE_PROJECT="${GCP_PROJECT_ID:?}"
status=0
while IFS='|' read -r expect what cost query; do
  case "$expect" in '' | '#'*) continue ;; esac
  read -ra args <<<"$query"
  if ! found="$(gcloud "${args[@]}" </dev/null)"; then
    echo "NOT CHECKED: $what"
    status=1
  elif [ -z "$found" ]; then
    echo "none: $what"
  else
    case "$expect" in
      gone) echo "LEFTOVER: $what (cost: $cost)"; status=1 ;;
      kept) echo "kept on purpose: $what (cost: $cost)" ;;
      *) echo "::error::unknown expectation $expect" >&2; exit 1 ;;
    esac
    while IFS= read -r name; do echo "  - $name"; done <<<"$found"
  fi
done <"${LEFTOVERS_CONF:-$(dirname "${BASH_SOURCE[0]}")/leftovers.conf}"
exit "$status"
