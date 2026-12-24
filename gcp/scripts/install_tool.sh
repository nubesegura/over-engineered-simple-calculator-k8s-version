#!/usr/bin/env bash
# Installs a pinned tool on a GitHub runner and checks its checksum. The versions come from versions.sh.
# Usage: bash gcp/scripts/install_tool.sh terragrunt|helm
set -euo pipefail

cd "${RUNNER_TEMP:?}"
case "${1:-}" in
  terragrunt)
    curl -fsSL -o terragrunt "https://github.com/gruntwork-io/terragrunt/releases/download/v${TERRAGRUNT_VERSION:?}/terragrunt_linux_amd64"
    echo "${TERRAGRUNT_SHA256:?}  terragrunt" | sha256sum -c -
    sudo install -m 0755 terragrunt /usr/local/bin/terragrunt ;;
  helm)
    curl -fsSL -o helm.tgz "https://get.helm.sh/helm-${HELM_VERSION:?}-linux-amd64.tar.gz"
    echo "${HELM_AMD64_SHA256:?}  helm.tgz" | sha256sum -c -
    tar -xzf helm.tgz --strip-components=1 linux-amd64/helm
    sudo install -m 0755 helm /usr/local/bin/helm ;;
  *) echo "Usage: bash gcp/scripts/install_tool.sh terragrunt|helm" >&2; exit 2 ;;
esac
