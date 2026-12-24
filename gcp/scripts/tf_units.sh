#!/usr/bin/env bash
# Previews units into saved plans, or applies exactly those plans. Needs a signed-in session.
# Usage: bash gcp/scripts/tf_units.sh preview|preview-destroy|apply <env> <plan folder> <unit>...
#   The units run in the order given. PROTECTED_TYPES: resource types that no plan may delete, replace or forget.
#   A unit whose dependency was never applied waits: its preview would need invented values. Run the stage again after
#   the apply. A removal skips the units that are already gone. Both facts come from the state in STATE_BUCKET.
set -euo pipefail

mode="$1" env="$2" plans="$3"
shift 3
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
: "${PROTECTED_TYPES:?}" "${STATE_BUCKET:?}" "${REPO_NAME:?}"
export TG_NON_INTERACTIVE=true TG_TF_FORWARD_STDOUT=true TF_IN_AUTOMATION=1
[ "$#" -gt 0 ] || { echo "::error::no units given" >&2; exit 2; }
mkdir -p "$plans"
saved() { echo "$plans/${1//\//-}.tfplan"; } # apps/<name> is a unit too
work="$(mktemp -d)" # logs and readable plans hold identifiers: they never leave the runner
trap 'rm -rf "$work"' EXIT

tg() { # unit, then the Terraform arguments
  local unit="$1"
  shift
  (cd "$repo/gcp/terraform/environments/$env/$unit" && terragrunt run -- "$@")
}
quiet() { # HIDE_VALUES=true shows only the title of each error
  "$@" >"$work/log" 2>&1 && return 0
  if [ "${HIDE_VALUES:-}" = true ]; then grep -oE 'Error: .*' "$work/log" >&2; else tail -n 40 "$work/log" >&2; fi
  return 1
}
load_states() { # the bucket always holds the state of the baseline: an empty list cannot be trusted
  gcloud storage objects list "gs://$STATE_BUCKET/**" --format='value(name)' >"$work/states"
  [ -s "$work/states" ] || { echo "::error::the state list could not be read" >&2; return 1; }
}
applied() { # unit: 0 when its state holds resources; one that cannot be read or understood stops the run
  local count object="$REPO_NAME/$env/$1/default.tfstate"
  grep -qxF "$object" "$work/states" || return 1
  { gcloud storage cat "gs://$STATE_BUCKET/$object" >"$work/state.json" &&
    count="$(jq -e '.resources | arrays | length' "$work/state.json" 2>/dev/null)"; } ||
    { echo "::error::the state of $1 could not be read" >&2; exit 1; }
  [ "$count" -gt 0 ]
}
missing_dependency() { # unit: prints the first dependency that was never applied
  local files=("$repo/gcp/terraform/environments/common/${1%%/*}.hcl" "$repo/gcp/terraform/environments/$env/$1/terragrunt.hcl")
  local name
  while IFS= read -r name; do
    if ! applied "$name"; then echo "$name"; return 0; fi
  done < <(sed -nE 's|^[[:space:]]*config_path[[:space:]]*=[[:space:]]*"\.\./([a-z-]+)"$|\1|p' "${files[@]}")
}
show() { tg "$1" show -json "$(saved "$1")" >"$work/plan.json"; } # only its errors reach the log of quiet
guard() { # unit: stops on a protected change, prints the others
  quiet show "$1"
  echo "### $1"
  jq -nr --arg protected "$PROTECTED_TYPES" -f "$repo/gcp/scripts/plan_guard.jq" "$work/plan.json"
}

case "$mode" in
  preview | preview-destroy)
    extra=()
    if [ "$mode" = preview-destroy ]; then extra=(-destroy); fi
    load_states
    for unit in "$@"; do
      if [ "$mode" = preview-destroy ]; then
        if ! applied "$unit"; then printf '### %s\nalready removed\n' "$unit"; continue; fi
      else
        waits="$(missing_dependency "$unit")"
        if [ -n "$waits" ]; then printf '### %s\nwaits for %s: apply, then run again\n' "$unit" "$waits"; continue; fi
      fi
      quiet tg "$unit" plan -input=false -no-color "${extra[@]}" -out="$(saved "$unit")"
      guard "$unit"
    done ;;
  apply)
    ready=()
    for unit in "$@"; do
      if [ -f "$(saved "$unit")" ]; then ready+=("$unit"); fi
    done
    for unit in "${ready[@]}"; do guard "$unit"; done
    for unit in "${ready[@]}"; do
      quiet tg "$unit" apply -input=false -no-color "$(saved "$unit")"
      echo "applied: $unit"
    done ;;
  *) echo "::error::unknown mode $mode" >&2; exit 2 ;;
esac
