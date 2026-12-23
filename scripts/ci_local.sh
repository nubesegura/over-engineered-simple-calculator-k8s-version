#!/usr/bin/env bash
# The commands of the jobs of .github/workflows/ci.yml, written once: the workflow and a developer call the same script.
# Usage: bash scripts/ci_local.sh [iac|python-core|chart|image|terraform ...]   (no argument: every job)
# Tool versions are read from the env block of ci.yml. On a computer every Python job gets its own environment under
# .venv/ci. Needs on PATH: the Python of PYTHON_VERSION, shellcheck (iac), helm (chart), docker with arm64 emulation
# (image), terraform and terragrunt (terraform). python-core needs TEST_DATABASE_URL (a throwaway PostgreSQL).
# No AWS credentials are used.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
ROOT="$PWD"
RUNNER_TEMP="${RUNNER_TEMP:-$(mktemp -d)}"

# version <NAME>: the environment wins; otherwise the value written in ci.yml.
version() {
  local value="${!1:-}"
  [ -n "$value" ] || value="$(sed -n "s/^  $1: \"\(.*\)\"\$/\1/p" "$ROOT/.github/workflows/ci.yml")"
  [ -n "$value" ] || { echo "::error::$1 is not set in ci.yml" >&2; exit 1; }
  printf '%s\n' "$value"
}

# python_env <job>: the runner of GitHub already has a clean interpreter; a computer gets a virtual environment.
python_env() {
  [ "${GITHUB_ACTIONS:-}" != "true" ] || return 0
  local dir="${CI_ENV_DIR:-$ROOT/.venv/ci}/$1"
  [ -x "$dir/bin/python" ] || "python$(version PYTHON_VERSION)" -m venv "$dir"
  # shellcheck disable=SC1091
  source "$dir/bin/activate"
}

job_iac() {
  python_env iac
  python -m pip install --disable-pip-version-check -r scripts/requirements-dev.txt
  python -m pip install --disable-pip-version-check "cfn-lint==$(version CFN_LINT_VERSION)" "aws-sam-cli==$(version SAM_CLI_VERSION)"

  shellcheck --version
  shellcheck -S warning scripts/loadtest/run.sh

  # cfn-lint (every template)
  cfn-lint --regions us-east-2 -- aws/templates/*.yaml

  # SAM validate (lint), dev and prod
  local env template
  for env in dev prod; do
    for template in aws/templates/*.yaml; do
      sam validate --lint --config-file ../samconfig.toml --config-env "$env" --region us-east-2 --template-file "$template"
    done
  done

  # Deployment scripts and template tests (coverage at least 85 percent)
  python -m pytest scripts/tests -q --cov=scripts --cov-fail-under=85

  # No account number or ARN with an account in the parameter files
  for env in dev prod; do
    if grep -nE '(^|[^0-9])[0-9]{12}([^0-9]|$)|arn:aws[a-z-]*:[a-z0-9-]*:[a-z0-9-]*:[0-9]{12}' "aws/parameters/${env}.json"; then
      echo "::error::aws/parameters/${env}.json holds an account number"
      exit 1
    fi
  done

  # Migrations contain only transactional SQL
  python scripts/check_migrations_sql.py

  # Rotation function tests (coverage at least 85 percent), ruff and mypy
  (
    cd src/rotation
    python -m pip install --disable-pip-version-check -r requirements.txt
    python -m pytest -q
    ruff check .
    ruff format --check .
    mypy app.py
  )

  # No environment file is tracked
  local tracked
  tracked="$(git ls-files '*.env' '.env' '.env.*' | grep -v -x '.env.example' || true)"
  if [ -n "$tracked" ]; then
    echo "::error::An environment file is tracked (file names below)"
    printf '%s\n' "$tracked"
    exit 1
  fi

  # Ruff and mypy on the deployment scripts
  ruff check scripts
  ruff format --check scripts
  mypy --config-file pyproject.toml scripts
}

job_python_core() {
  : "${TEST_DATABASE_URL:?set it to a throwaway PostgreSQL with a superuser}"
  python_env python-core
  cd src/backend/calculator_core
  export PYTHONPATH=src
  python -m pip install --disable-pip-version-check -r requirements-dev.txt

  # Ruff (lint and format), mypy (strict), layering (import-linter)
  ruff check .
  ruff format --check .
  mypy
  lint-imports

  # Tests (coverage at least 85 percent, PostgreSQL service)
  python -m pytest -q

  # The tests marked postgres skip themselves without TEST_DATABASE_URL; a skipped test here would hide a broken
  # service, so the job fails unless every one of them ran and passed.
  python -m pytest -m postgres -rs -q --no-cov -p no:cacheprovider | tee "$RUNNER_TEMP/postgres-tests.txt"
  if grep -qi "skipped" "$RUNNER_TEMP/postgres-tests.txt"; then
    echo "::error::The PostgreSQL tests were skipped: TEST_DATABASE_URL or the service is not working"
    exit 1
  fi
  grep -qE "[0-9]+ passed" "$RUNNER_TEMP/postgres-tests.txt" || { echo "::error::No PostgreSQL test passed"; exit 1; }

  # Consistent dependencies (pip check)
  python -m pip check

  # pip-audit is pinned to the job (its own dependencies are not hash-locked, so the tool itself is not fully
  # reproducible). It fails on any known vulnerability of the pinned runtime requirements: it cannot filter
  # by severity, and a finding is reviewed by the owner instead of waved through.
  python -m pip install --disable-pip-version-check "pip-audit==$(version PIP_AUDIT_VERSION)"
  pip-audit -r requirements.txt --no-deps --disable-pip --strict
}

job_chart() {
  python_env chart
  python -m pip install --disable-pip-version-check -r scripts/requirements-dev.txt
  helm version --short

  # Helm lint (dev and prod). Placeholder values only (chart/README.md lists the ones a deployment passes); prod also
  # needs the WAF ARN.
  local env extra
  for env in dev prod; do
    extra=()
    if [ "$env" = "prod" ]; then
      extra+=(--set-string "ingress.wafAclArn=arn:aws:wafv2:us-east-2:000000000000:regional/webacl/example/00000000-0000-0000-0000-000000000000")
    fi
    helm lint chart -f "chart/values-${env}.yaml" --namespace calculator \
      --set-string image.repository=registry.example.invalid/calc/app \
      --set-string "image.digest=sha256:$(printf 'a%.0s' {1..64})" \
      --set-string app.alertsTopicArn=arn:aws:sns:us-east-2:000000000000:example-alerts \
      --set-string app.appSecretArn=arn:aws:secretsmanager:us-east-2:000000000000:secret:example-app \
      --set-string 'app.masterSecretArn=arn:aws:secretsmanager:us-east-2:000000000000:secret:rds!db-1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d-AbC123' \
      --set-string app.dbHost=proxy.example.invalid \
      --set-string app.dbInstanceHost=instance.example.invalid \
      --set-string ingress.certificateArn=arn:aws:acm:us-east-2:000000000000:certificate/example \
      --set-string ingress.securityGroupId=sg-0123456789abcdef0 \
      --set-string ingress.backendSecurityGroupId=sg-0fedcba9876543210 \
      --set-string auth.userPoolId=us-east-2_ExamplePool \
      --set-string auth.appClientId=exampleclientid123 \
      "${extra[@]}"
  done

  # Chart tests (helm on PATH, none skipped)
  python -m pytest chart/tests -q -rs | tee "$RUNNER_TEMP/chart-tests.txt"
  if grep -qi "skipped" "$RUNNER_TEMP/chart-tests.txt"; then
    echo "::error::Chart tests were skipped: helm is not working on the runner"
    exit 1
  fi

  # Ruff and mypy on the chart tests
  ruff check chart/tests
  ruff format --check chart/tests
  mypy --config-file pyproject.toml chart/tests
}

# Nothing is pushed to a registry; the image stays on the computer that builds it. The build downloads the RDS CA
# bundle from truststore.pki.rds.amazonaws.com and the four Amazon roots (pinned by SHA-256) from amazontrust.com into
# one trust file (/app/db-trust-bundle.pem), built and validated by src/rotation/package_bundle.py.
job_image() {
  if [ ! -f src/backend/Dockerfile ]; then
    echo "::notice::src/backend/Dockerfile does not exist (task 4.5): the image checks are skipped"
    return 0
  fi
  export DOCKER_BUILDKIT=1
  local image="${IMAGE:-calculator-ci:local}" ids rc code
  docker buildx build --load --platform linux/arm64 --build-context rotation=src/rotation \
    -f src/backend/Dockerfile --tag "$image" src/backend

  # The image runs as uid 10001 and gid 10001 (non-root)
  ids=$(docker run --rm --platform linux/arm64 --entrypoint id "$image")
  echo "Image user: $ids"
  case "$ids" in
    uid=10001*gid=10001*) ;;
    *) echo "::error::The image must run as uid=10001 gid=10001"; exit 1 ;;
  esac

  # The dispatcher refuses unknown commands and an unconfigured worker
  rc=0
  docker run --rm --platform linux/arm64 "$image" nonsense 2> "$RUNNER_TEMP/unknown.txt" || rc=$?
  cat "$RUNNER_TEMP/unknown.txt"
  [ "$rc" -eq 2 ] && grep -q "Usage: calculator" "$RUNNER_TEMP/unknown.txt" || { echo "::error::An unknown command must print the usage and exit 2"; exit 1; }
  rc=0
  docker run --rm --platform linux/arm64 "$image" ingest > "$RUNNER_TEMP/ingest.txt" 2>&1 || rc=$?
  cat "$RUNNER_TEMP/ingest.txt"
  [ "$rc" -eq 1 ] && grep -q "Invalid configuration" "$RUNNER_TEMP/ingest.txt" || { echo "::error::ingest without its settings must exit 1 and name the missing configuration"; exit 1; }

  # The service starts and answers /health. The pod settings of the chart, with fake values: the connection pool opens
  # in the background, so /health answers without a reachable database or AWS. Read-only root filesystem and one
  # writable /tmp, as in the cluster.
  trap 'docker rm --force calculator-add > /dev/null 2>&1 || true' EXIT
  docker run --detach --name calculator-add --platform linux/arm64 --read-only --tmpfs /tmp:rw,noexec,nosuid,uid=10001,gid=10001 \
    --publish 8443:8443 --env AWS_REGION=us-east-2 --env ENVIRONMENT=ci \
    --env ALERTS_TOPIC_ARN=arn:aws:sns:us-east-2:000000000000:example-alerts \
    --env APP_SECRET_ARN=arn:aws:secretsmanager:us-east-2:000000000000:secret:example-app \
    --env DB_HOST=db.example.invalid --env DB_NAME=calculator \
    --env ALLOWED_ORIGIN=https://example.invalid \
    --env SSL_ROOT_CERT=/app/db-trust-bundle.pem \
    "$image" add
  code=000
  for _ in $(seq 1 30); do
    code=$(curl -ksS -o "$RUNNER_TEMP/health.json" -w '%{http_code}' https://localhost:8443/health || true)
    [ "$code" = "200" ] && break
    sleep 2
  done
  echo "GET /health -> $code"
  cat "$RUNNER_TEMP/health.json" || true; echo
  if [ "$code" != "200" ]; then docker logs calculator-add; echo "::error::/health did not answer 200"; exit 1; fi
  python3 -m json.tool "$RUNNER_TEMP/health.json" > /dev/null
}

# Offline checks of the Terraform path. init downloads the pinned blocks and the provider; nothing reaches AWS: the
# credentials are removed and every component test mocks its only provider.
job_terraform() {
  local name component work tf=aws/terraform
  for name in $(compgen -e); do
    case "$name" in AWS_*) unset "$name" ;; esac
  done
  export AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null AWS_EC2_METADATA_DISABLED=true
  printf 'terraform: %s (CI pins %s)\n' "$(terraform version | head -n 1)" "$(version TERRAFORM_VERSION)"
  printf 'terragrunt: %s (CI pins %s)\n' "$(terragrunt --version | head -n 1)" "$(version TERRAGRUNT_VERSION)"

  terraform fmt -check -recursive "$tf"
  (cd "$tf/environments" && terragrunt hcl fmt --check)

  # Block sources pinned by tag and recorded commit
  python3 scripts/block_pins.py

  # An empty state bucket name stops the run
  (
    cd "$tf/environments/dev/security"
    export SUPPORT_EMAIL=ci@example.invalid
    if TG_STATE_BUCKET="" terragrunt render > "$RUNNER_TEMP/render.log" 2>&1; then
      echo "::error::The configuration was accepted without a state bucket name"
      exit 1
    fi
    grep -q 'TG_STATE_BUCKET is empty' "$RUNNER_TEMP/render.log" || { echo "::error::Unexpected error without a state bucket name"; exit 1; }
    TG_STATE_BUCKET=placeholder-state terragrunt render > /dev/null
  )

  for component in "$tf"/components/*/; do
    name="$(basename "$component")"
    work="$(mktemp -d "$RUNNER_TEMP/tf-$name-XXXXXX")"
    # A clean copy, with the provider lock of the dev unit: the working tree stays untouched.
    tar -C "$component" --exclude=.terraform --exclude=.terraform.lock.hcl -cf - . | tar -C "$work" -xf -
    cp "$tf/environments/dev/$name/.terraform.lock.hcl" "$work/"
    ls "$work"/tests/*.tftest.hcl > /dev/null || { echo "::error::Component $name has no tests"; exit 1; }
    echo "==> $name: init (no backend), validate, mocked tests"
    timeout 600 terraform -chdir="$work" init -backend=false -input=false -lockfile=readonly
    timeout 300 terraform -chdir="$work" validate
    timeout 600 terraform -chdir="$work" test
  done
}

jobs=("$@")
[ "${#jobs[@]}" -gt 0 ] || jobs=(iac python-core chart image terraform)
for job in "${jobs[@]}"; do
  case "$job" in
    iac | python-core | chart | image | terraform) ;;
    *) echo "::error::Unknown job $job" >&2; exit 2 ;;
  esac
  echo "==> JOB $job"
  # A subshell per job: its directory, variables and environment do not reach the next one; -e stops the script.
  (
    "job_${job//-/_}"
  )
done
