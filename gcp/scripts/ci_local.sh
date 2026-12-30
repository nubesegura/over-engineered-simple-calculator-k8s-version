#!/usr/bin/env bash
# Checks of the Google Cloud version, written once: .github/workflows/gcp-ci.yml and a developer call the same script.
# The shared core (lint, types, tests of src/) stays in scripts/ci_local.sh. No cloud credentials are used.
# Usage: bash gcp/scripts/ci_local.sh [scripts|chart|image|firestore|terraform ...]   (no argument: every job)
# Needs on PATH, at the versions of gcp/scripts/versions.sh: Python, shellcheck and jq (scripts), helm (chart), docker
# (image with arm64 emulation, firestore), terraform and terragrunt (terraform).
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."
ROOT="$PWD"
scratch="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/gcp-ci.XXXXXX")"
trap 'rm -rf "$scratch"' EXIT
set -a
eval "$(bash gcp/scripts/versions.sh)"
set +a
# Something that is not simulated must fail here, never find a personal sign-in.
unset GOOGLE_CREDENTIALS GOOGLE_OAUTH_ACCESS_TOKEN
export GOOGLE_APPLICATION_CREDENTIALS=/nonexistent

# Emulator of Firestore: google-cloud-cli:emulators. Refresh the digest by hand, like the other images.
FIRESTORE_IMAGE="gcr.io/google.com/cloudsdktool/google-cloud-cli@sha256:a3c59aaecf004bc3f1d17fa32e2603480b443357886350aed6a7089ee9a6f836"

fail() { echo "::error::$1" >&2; exit 1; }
# python_env <name>: a runner of GitHub has a clean interpreter; a computer gets a virtual environment.
python_env() {
  [ "${GITHUB_ACTIONS:-}" != true ] || return 0
  local dir="${CI_ENV_DIR:-$ROOT/.venv/ci}/$1"
  [ -x "$dir/bin/python" ] || "python$PYTHON_VERSION" -m venv "$dir"
  # shellcheck disable=SC1091
  source "$dir/bin/activate"
}
none_skipped() { # file with the output of pytest -rs
  if grep -qi "skipped" "$1"; then fail "tests were skipped: a tool or a service is missing"; fi
}

job_scripts() {
  python_env gcp
  python -m pip install -q --disable-pip-version-check -r scripts/requirements-dev.txt "pip-audit==$PIP_AUDIT_VERSION"
  shellcheck gcp/scripts/*.sh
  ruff check gcp/scripts
  ruff format --check gcp/scripts
  MYPYPATH=scripts:gcp/scripts mypy --config-file pyproject.toml gcp/scripts
  COVERAGE_FILE="$scratch/coverage" python -m pytest gcp/scripts/tests -q --cov=preflight --cov=smoke --cov-fail-under=85
  pip-audit -r src/backend/calculator_core/requirements-gcp.txt --no-deps --disable-pip --strict

  # Project, billing, organization and account identifiers, and real e-mail addresses. Only the place is shown.
  local bad='\b[0-9A-F]{6}-[0-9A-F]{6}-[0-9A-F]{6}\b|\b[0-9]{12}\b|\b(organizations|folders|projects)/[0-9]{6,}'
  bad+='|\bprj-[a-z0-9-]+-(dev|prod)\b|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'
  local allowed='^((123456789012|000000000000)|(organizations|folders|projects)/123456789012|.*@example\.(com|org)|.*@(example|mock)[a-z-]*\.iam\.gserviceaccount\.com)$'
  local hits
  hits="$(git ls-files -co --exclude-standard -z -- gcp src/backend/Dockerfile.gcp src/backend/migrations-gcp \
    '.github/workflows/gcp-*' .github/actions/gcp-session | xargs -0 -r grep -IoHnE "$bad" -- 2>/dev/null |
    ALLOWED="$allowed" awk -F: '{ v = $0; sub(/^[^:]*:[^:]*:/, "", v); if (v !~ ENVIRON["ALLOWED"]) print $1 ":" $2 }' | sort -u)" || true
  [ -z "$hits" ] || fail "identifier or e-mail address (value not shown) in: ${hits//$'\n'/ }"
  echo "identifiers: none"
}

job_chart() {
  python_env gcp
  python -m pip install -q --disable-pip-version-check -r scripts/requirements-dev.txt
  helm version --short
  python -m pytest gcp/chart/tests -q -rs | tee "$scratch/chart.txt"
  none_skipped "$scratch/chart.txt"
  ruff check gcp/chart/tests
  ruff format --check gcp/chart/tests
  MYPYPATH=chart/tests mypy --config-file pyproject.toml gcp/chart/tests
}

# Nothing is pushed: the image stays on the computer that builds it. The build downloads the Cloud SQL certificates,
# pinned by SHA-256.
job_image() {
  local image="${IMAGE:-calculator-gcp-ci:local}" service code
  docker buildx build --load --provenance=false --platform linux/arm64 -f src/backend/Dockerfile.gcp --tag "$image" src/backend
  # The settings of the chart, with fake values, and the file system of the pod
  local run=(docker run --platform linux/arm64 --read-only --tmpfs "/tmp:rw,noexec,nosuid,uid=10001,gid=10001"
    --env CLOUD_PROVIDER=gcp --env GCP_PROJECT_ID=example-project --env ENVIRONMENT=ci
    --env DATA_STORE=firestore --env FIRESTORE_DATABASE=example --env ALLOWED_ORIGIN=https://example.invalid
    --env COGNITO_ISSUER=https://cognito-idp.us-east-2.amazonaws.com/us-east-2_ExamplePl
    --env COGNITO_CLIENT_ID=exampleclientid123 --env CURSOR_KEY_SECRET_ID=example-cursor
    --env INGEST_SUBSCRIPTION=example --env INGEST_BUCKET=example
    # With an emulator address the client asks for no credentials; nothing listens there
    --env FIRESTORE_EMULATOR_HOST=127.0.0.1:1)

  [[ "$("${run[@]}" --rm --entrypoint id "$image")" == uid=10001*gid=10001* ]] || fail "the image must run as 10001:10001"
  "${run[@]}" --rm --entrypoint python "$image" -c \
    'import importlib.util as u, sys; sys.exit(any(u.find_spec(n) for n in ("boto3", "botocore")))' || fail "the image holds the AWS library"
  code=0
  "${run[@]}" --rm "$image" nonsense 2>"$scratch/unknown.txt" || code=$?
  [[ "$code" -eq 2 && "$(<"$scratch/unknown.txt")" == *"Usage: calculator"* ]] || fail "an unknown command must print the usage and exit 2"
  code=0
  "${run[@]}" --rm --env GCP_PROJECT_ID= "$image" add >"$scratch/config.txt" 2>&1 || code=$?
  [[ "$code" -eq 1 && "$(<"$scratch/config.txt")" == *"GCP_PROJECT_ID is required"* ]] || fail "a missing setting must be named, with exit 1"

  trap 'docker rm --force calculator-gcp-ci >/dev/null 2>&1 || true' EXIT
  for service in add sub mul div; do
    docker rm --force calculator-gcp-ci >/dev/null 2>&1 || true
    "${run[@]}" --detach --name calculator-gcp-ci --publish 127.0.0.1:8444:8443 "$image" "$service" >/dev/null
    code=000
    for _ in $(seq 1 45); do
      code="$(curl -ksS -o "$scratch/health.json" -w '%{http_code}' https://localhost:8444/health 2>/dev/null || true)"
      [ "$code" != 200 ] || break
      sleep 2
    done
    [ "$code" = 200 ] || { docker logs calculator-gcp-ci; fail "$service: /health answered $code"; }
    [ "$(curl -ksS -o /dev/null -w '%{http_code}' -X POST -d '{"a":1,"b":2}' "https://localhost:8444/api/v1/$service")" = 401 ] ||
      fail "$service must refuse a request without a token"
    echo "$service: starts, /health 200, 401 without a token"
  done
  docker rm --force calculator-gcp-ci >/dev/null

  # These two read a cloud service when they start: here they must accept the settings, load every library and stop only
  # because there is no Google identity.
  for service in history ingest; do
    "${run[@]}" --rm --env GCE_METADATA_HOST=127.0.0.1:1 "$image" "$service" >"$scratch/$service.txt" 2>&1 || true
    grep -q DefaultCredentialsError "$scratch/$service.txt" || { tail -5 "$scratch/$service.txt"; fail "$service stopped for another reason"; }
    echo "$service: settings and libraries accepted, stops without a Google identity"
  done
}

job_firestore() { # the contract tests of the store, against the emulator
  python_env gcp-core
  python -m pip install -q --disable-pip-version-check -r src/backend/calculator_core/requirements-dev.txt
  trap 'docker rm --force calculator-firestore >/dev/null 2>&1 || true' EXIT
  docker run --detach --name calculator-firestore --publish 127.0.0.1:8181:8080 "$FIRESTORE_IMAGE" \
    gcloud emulators firestore start --host-port=0.0.0.0:8080 --project=example-project >/dev/null
  curl -fsS --retry 40 --retry-delay 2 --retry-all-errors -o /dev/null http://127.0.0.1:8181/ 2>/dev/null || fail "the emulator did not start"
  cd src/backend/calculator_core
  FIRESTORE_EMULATOR_HOST=127.0.0.1:8181 PYTHONPATH=src python -m pytest -q -rs --no-cov \
    tests/adapters/test_firestore_contract.py | tee "$scratch/firestore.txt"
  none_skipped "$scratch/firestore.txt"
}

job_terraform() {
  local tf=gcp/terraform work="$scratch/terraform" unit name
  [[ "$(terraform version | head -1)" == "Terraform v$TERRAFORM_VERSION" ]] || fail "Terraform $TERRAFORM_VERSION is required"
  terraform fmt -check -recursive "$tf"
  (cd "$tf/environments" && terragrunt hcl fmt --check)
  python3 gcp/scripts/preflight.py config --env dev
  python3 gcp/scripts/preflight.py config --env prod

  # A copy: the working tree stays untouched
  mkdir -p "$work"
  cp -r "$tf/components" "$work/"
  export TF_IN_AUTOMATION=1 TF_PLUGIN_CACHE_DIR="${TF_PLUGIN_CACHE_DIR:-$scratch/plugins}"
  mkdir -p "$TF_PLUGIN_CACHE_DIR"
  for unit in "$work"/components/*/; do # one at a time: the shared plugin cache does not support concurrent downloads
    name="$(basename "$unit")"
    terraform -chdir="$unit" init -backend=false -input=false -no-color >"$scratch/$name.init" 2>&1 || { cat "$scratch/$name.init"; fail "init of $name"; }
  done
  for unit in "$work"/components/*/; do
    name="$(basename "$unit")"
    check_unit "$unit" >"$scratch/$name.log" 2>&1 && touch "$scratch/$name.ok" &
  done
  wait
  for unit in "$work"/components/*/; do
    name="$(basename "$unit")"
    echo "==> $name"
    cat "$scratch/$name.log"
  done
  for unit in "$work"/components/*/; do
    [ -f "$scratch/$(basename "$unit").ok" ] || fail "$(basename "$unit") failed"
  done
}
# validate, and tests in which every provider is simulated. Only random may be real: Terraform cannot simulate its
# ephemeral resource, and it only computes on this machine.
check_unit() {
  cd "$1" || return 1
  terraform validate -no-color || return 1
  local file provider providers
  compgen -G 'tests/*.tftest.hcl' >/dev/null || { echo "no tests"; return 1; }
  providers="$(terraform providers | grep -oE 'registry\.terraform\.io/[^]]+' | sort -u)" || return 1
  for file in tests/*.tftest.hcl; do
    for provider in $providers; do
      [ "$provider" != registry.terraform.io/hashicorp/random ] || continue
      grep -qE "^mock_provider \"${provider##*/}\"" "$file" || { echo "$file does not simulate $provider"; return 1; }
    done
    if grep -nE '^[[:space:]]*provider[[:space:]]+"' "$file"; then echo "$file declares a real provider"; return 1; fi
  done
  terraform test -no-color
}

jobs=("$@")
[ "${#jobs[@]}" -gt 0 ] || jobs=(scripts chart image firestore terraform)
for job in "${jobs[@]}"; do
  case "$job" in
    scripts | chart | image | firestore | terraform) ;;
    *) echo "::error::Unknown job $job" >&2; exit 2 ;;
  esac
  echo "==> JOB $job"
  # A subshell per job: its directory, variables and environment do not reach the next one; -e stops the script.
  ("job_$job")
done
