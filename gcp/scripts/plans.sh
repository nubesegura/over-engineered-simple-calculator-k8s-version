#!/usr/bin/env bash
# Carries the saved plans from the run that shows them to the later run, started by hand, that applies them. Nothing else
# is applied: the second run needs the number of the first one and the digest that it printed. Only the last preview is
# valid: "save" deletes the plans of the earlier ones.
# Plans hold identifiers, so they travel through the private state bucket.
# Usage: bash gcp/scripts/plans.sh save|get <plan folder> <purpose>   purpose: what the plans do, the same text in both runs
#        bash gcp/scripts/plans.sh delete                             after use: a plan is applied once
# Environment: STATE_BUCKET, REPO_NAME, ENVIRONMENT, GITHUB_SHA, GITHUB_RUN_ID; get and delete also PREVIEW_RUN;
# get also PLAN_DIGEST.
set -euo pipefail

: "${STATE_BUCKET:?}" "${REPO_NAME:?}" "${ENVIRONMENT:?}"
place="$REPO_NAME/$ENVIRONMENT/_plans"
store="gs://$STATE_BUCKET/$place"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
fail() { echo "::error::$1" >&2; exit 1; }
run_number() { [[ "${PREVIEW_RUN:-}" =~ ^[0-9]{1,20}$ ]] || fail "preview_run must be the number of the preview run"; }

case "${1:-}" in
  save)
    folder="$2" purpose="$3"
    # The whole bucket, which is never empty: the listing of a folder without plans could fail
    gcloud storage objects list "gs://$STATE_BUCKET/**" --format='value(name)' >"$work/objects"
    while IFS= read -r object; do
      gcloud storage rm "gs://$STATE_BUCKET/$object" </dev/null >&2
    done < <(grep -E "^$place/[0-9]+\.tar$" "$work/objects" || true)
    if ! compgen -G "$folder/*.tfplan" >/dev/null; then echo "No plan to apply."; exit 0; fi
    jq -n --arg purpose "$purpose" '{purpose: $purpose, environment: env.ENVIRONMENT, commit: env.GITHUB_SHA, run: env.GITHUB_RUN_ID}' \
      >"$folder/manifest.json"
    tar -C "$folder" -cf "$work/plans.tar" .
    gcloud storage cp "$work/plans.tar" "$store/${GITHUB_RUN_ID:?}.tar" >&2
    printf '### To apply exactly these changes\nRun this workflow again, from the same commit, with:\n'
    printf -- '- preview_run: %s\n- plan_digest: %s\n' "$GITHUB_RUN_ID" "$(sha256sum "$work/plans.tar" | cut -d' ' -f1)" ;;
  get)
    folder="$2" purpose="$3"
    run_number
    [[ "${PLAN_DIGEST:-}" =~ ^[0-9a-f]{64}$ ]] || fail "plan_digest must be the digest that the preview printed"
    gcloud storage cp "$store/$PREVIEW_RUN.tar" "$work/plans.tar" >&2 || fail "the preview $PREVIEW_RUN has no plans, or they were already used"
    [ "$(sha256sum "$work/plans.tar" | cut -d' ' -f1)" = "$PLAN_DIGEST" ] || fail "the plans are not the ones of that digest"
    mkdir -p "$folder"
    tar -C "$folder" -xf "$work/plans.tar"
    while IFS='|' read -r name expected; do
      [ "$(jq -r --arg name "$name" '.[$name] // ""' "$folder/manifest.json")" = "$expected" ] ||
        fail "the preview was made for another $name: make a new one"
    done <<<"environment|$ENVIRONMENT
purpose|$purpose
commit|${GITHUB_SHA:?}
run|$PREVIEW_RUN"
    echo "Plans of the preview $PREVIEW_RUN accepted." ;;
  delete)
    run_number
    gcloud storage rm "$store/$PREVIEW_RUN.tar" ;;
  *) echo "Usage: bash gcp/scripts/plans.sh save|get|delete ..." >&2; exit 2 ;;
esac
