#!/usr/bin/env bash
# Prints NAME=value for the tool versions written in .github/workflows/ci.yml, so that both versions use the same ones.
# Usage: bash gcp/scripts/versions.sh   (in a workflow: >> "$GITHUB_ENV")
set -euo pipefail
sed -nE 's/^  ((PYTHON|HELM|TERRAFORM|TERRAGRUNT|PIP_AUDIT)[A-Z0-9_]*): "(.*)"$/\1=\3/p' \
  "$(dirname "${BASH_SOURCE[0]}")/../../.github/workflows/ci.yml"
