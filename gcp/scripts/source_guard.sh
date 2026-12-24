#!/usr/bin/env bash
# Stops a deployment while a shared block comes from a local path or is not pinned to a tag or commit.
# Usage: bash gcp/scripts/source_guard.sh   (local components of this repository are allowed)
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
pinned='^git::.*[?&]ref=(v[0-9]+\.[0-9]+\.[0-9]+|[0-9a-f]{40})$'
bad=0
if [ ! -d "$repo/gcp/terraform" ]; then echo "NOTICE: no Terraform yet"; exit 0; fi
while IFS=: read -r file line text; do
  value="$(sed -E 's/^[[:space:]]*source[[:space:]]*=[[:space:]]*"(.*)"[^"]*$/\1/' <<<"$text")"
  case "$value" in
    git::*) [[ "$value" =~ $pinned ]] && continue ;;
    *blocks/*) ;; # a shared block, through a local link or a copy
    ./* | ../*) # inside this repository only
      [[ "$(realpath -m "$(dirname "$file")/$value")" == "$repo"/* ]] && continue ;;
    "\${"*) [[ "$value" == *'/components/'* ]] && continue ;;
    hashicorp/*) continue ;;
  esac
  echo "::error::${file#"$repo"/}:$line: source is local or not pinned" >&2
  bad=1
done < <(grep -rnE --include='*.tf' --include='*.hcl' --exclude-dir=.terraform --exclude-dir=.terragrunt-cache \
  '^[[:space:]]*source[[:space:]]*=' "$repo/gcp/terraform" || true)
exit "$bad"
