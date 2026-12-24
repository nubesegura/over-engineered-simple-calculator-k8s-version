# Technical documentation

## Stack

Python 3.14 (Starlette, uvicorn), one arm64 image, Helm chart deployed by Argo CD, CloudFormation and SAM. The network, the EKS cluster, Argo CD, the load balancer controller and the S3 and DynamoDB gateway endpoints belong to the platform repository (`nubesegura-aws-eks-platform`). Code is layered: `domain`, `application`, `adapters`, `config` in `src/backend/calculator_core`.

## Workloads

| Workload | Kind | dev replicas | Identity |
|---|---|---|---|
| `add`, `sub`, `mul`, `div` | HTTPS service on 8443 | 1 to 2 (CPU autoscaling) | `calc` |
| `history` | HTTPS service on 8443 | 1 to 2 | `history` |
| `ingest` | Queue worker | 1 | `ingest` |
| `migrate` | Job before each sync, PostgreSQL only | - | `migrate` |

In `prod` the minimum is 2 replicas. Pods get AWS credentials through EKS Pod Identity. Each service creates a self-signed certificate at start for the hop from the load balancer. `/health` does not use the data store.

## Data models

**PostgreSQL** (`src/backend/migrations/`): table `calculations` (`calculation_id` uuid primary key, `operation`, `operand_a`, `operand_b`, `result` numeric, `occurred_at` timestamptz, `correlation_id`), with an index on time and id. The application user `calc_app` can only select and insert.

**DynamoDB**: one on-demand table, keys `pk` and `sk`, no index. A calculation is two items written in one transaction:

| Item | `pk` | `sk` | Attributes |
|---|---|---|---|
| History row | `HISTORY` | `<UTC time>#<id>` | operation, operands, result (text), `correlation_id` |
| Id marker | `ID#<id>` | `ID` | none; written only if absent |

A batch is written in transactions of 50 rows. Throttling and conflicts are retried with backoff.

## Configuration

GitHub environment variables: `AWS_REGION`, `COGNITO_USER_POOL_ID`, `COGNITO_APP_CLIENT_ID`, `GITOPS_APP_ID`, `CONFIG_REPOSITORY`, and two optional ones:

| Variable | Values | Limits |
|---|---|---|
| `DATA_STORE` | `postgres` (default), `dynamodb` | `dynamodb` only in `dev` with CloudFormation |
| `IAC_TOOL` | `cloudformation` (default), `terraform` | `terraform` only in `dev`; see [ADR 0001](adr/0001-terraform-central-blocks.md). The Terraform path is written, on hold and has never been deployed |

Secrets: `ROLE_ARN`, `AWS_ACCOUNT_ID`, `SUPPORT_EMAIL`, `GITOPS_APP_PRIVATE_KEY`. Per-environment values are in `aws/parameters/<env>.json`.

Pod settings: `DATA_STORE=dynamodb` needs `HISTORY_TABLE_NAME`. Otherwise the pods need `APP_SECRET_ARN`, `DB_HOST`, `DB_NAME` and `SSL_ROOT_CERT`. `history` also needs `CURSOR_KEY_SECRET_ARN`.

## Delivery

| Workflow | Use |
|---|---|
| `ci.yml`, `custom-rules-scan.yml` | Quality gates on pull requests and pushes |
| `deploy-dev.yml` | Manual. `mode`: `deploy` or `review-only` (change sets are checked, nothing runs) |
| `deploy-prod.yml` | `main` only, plan first. Apply is refused today: `prod` has never been deployed |
| `destroy.yml` | `dev` only, from `develop` |

A deployment reads the platform contract in SSM (`/platform/<env>/...`), deploys the stacks with guarded change sets (a removal or replacement stops it), writes the chart values to SSM, pushes the image and records its digest in the configuration repository. It then waits for the load balancer, publishes its address for the shared API edge and deploys the last stacks. Argo CD runs the chart; nothing here runs `helm` or `kubectl`.

## Runbook

All runs are GitHub workflow runs. The platform must be up.

### Deploy

1. Run **Deploy DEV**. For a preview, use `mode=review-only`. It stops at the storage stack and does not evaluate alarms or pods.
2. Confirm the SNS e-mail subscription the first time.
3. If the load balancer is new, deploy the shared resources repository again so DNS reads the new address.

### Switch dev to DynamoDB

Change `DATA_STORE` only when no deployment is running or queued.

1. Set `DATA_STORE=dynamodb`.
2. Run **Deploy DEV** with `review-only`, then `deploy`. It adds the `history` stack and the table permissions. PostgreSQL stays. If the review fails because `history` is still `DELETE_IN_PROGRESS`, run it again.
3. Run the platform workflow `register-app`. The pods change only now.
4. Run the store test.

History is not copied. While the pods are replaced, rows can land in either store.

### Store test

1. With a temporary user, call the four operations and check that the history lists them.
2. Upload a one-row CSV file. It must reach `processed/` and the history (an old date puts it on the last page).
3. In DynamoDB, look for the item `ID#<calculation_id>` of each operation. It exists only if the table answered.

### Remove the unused PostgreSQL

This deletes the database and its history. There is no snapshot.

1. Run **Destroy DEV** with `scope=unused-store`, `mode=plan`. Read the list and the proxy connection count.
2. Run it again with `mode=destroy`, `confirm=<repository name>` and `store_test_passed` checked. It refuses to run if the proxy had clients in the last 15 minutes.
3. The run ends by checking by name that nothing of PostgreSQL is left. It can be repeated if it stops halfway.

The application is not disabled and the load balancer does not change.

### Return to PostgreSQL (not proven)

This path has not been run. It creates a new, empty database.

1. Set `DATA_STORE=postgres` and run **Deploy DEV**.
2. When the first job ends, run `register-app`. The migration creates the database user, and the proxy target waits for it (about 20 minutes). If that stack rolls back, use "Re-run failed jobs".
3. The first rotation test can fail, because the rotation stack is created before the user. Then rotate once by hand:

```
aws secretsmanager rotate-secret --secret-id sm-useast2-oecalc-eks-app-dev --profile <profile> --region us-east-2
```

4. Run the store test. No item must appear in the table.

### Destroy dev

Run **Destroy DEV** (`scope=environment`) with `mode=plan`, then `mode=destroy` with `confirm=<repository name>`. It disables the application, waits for the load balancer to go, removes its registration, deletes the stacks and checks for leftovers. The `history` stack, the table and its key are kept. Then deploy the shared resources repository again and set `API_WEIGHT_EKS` to 0.

### Secrets and rotation

In PostgreSQL mode the application and master secrets rotate every 3 days, in a window that starts at 14:00 UTC. The rotation function alternates between `calc_app` and `calc_app_clone`. The cursor key is not rotated. A new value only invalidates open cursors.

### Alarms

All go to the alerts e-mail. Names are `alm-useast2-oecalc-eks-<name>-<env>`.

| Alarm | What to check |
|---|---|
| `healthy-hosts-<service>` | Pods of that service |
| `alb-5xx`, `target-5xx` | Load balancer and pod logs |
| `ingest-dlq`, `ingest-queue-age` | Worker pod, the file in `incoming/`, its report |
| `history-read-throttles`, `history-write-throttles` | DynamoDB. A 5 MB file fires the write alarm once; it clears alone |
| `rds-*`, `proxy-*`, `db-rotation-errors` | PostgreSQL mode: database, proxy, rotation function |

### Logs

Pods write one JSON object per line to standard output, with the request id that the error answer returns. Read them with `kubectl` through the access of the platform. In PostgreSQL mode the proxy and the rotation function log to CloudWatch.

## Operating limits

- The DynamoDB history uses one partition: about 500 rows per second at most.
- Measured in `dev` on 2026-12-24: a 5 MB file with 137,279 rows took about 6 minutes, and 3.6 minutes the second time. Each row was stored once.
- With the history table, a message stays hidden 900 seconds (300 without it).
- Nothing copies history between stores.
- The platform turns the NAT gateway of `dev` off at night.
- A database outage makes requests fail fast (3 seconds to get a connection).

## Google Cloud version

Built and tested only locally, **never deployed**. How to deploy, operate and remove it is in [runbook-gcp.md](runbook-gcp.md); its parts are in [architecture.md](architecture.md#google-cloud-version).

**Code.** The core is the same. `CLOUD_PROVIDER=gcp` chooses the Google adapters; without it, everything works as on AWS. `src/backend/Dockerfile.gcp` builds the Google image, from `requirements-gcp.txt` and without the AWS library.

**Chart.** `gcp/chart` wraps `chart/` and adds the route, the health checks and the Google settings. The workloads, their replicas and their sizes are those of the table above.

**Firestore**: collection `calculations`. The document id is the calculation id, so a second save changes nothing. Fields: `occurred_at` (timestamp), `operation`, `operand_a`, `operand_b` and `result` (text, so the decimals are exact), `correlation_id`. The order is time and then id, both descending. A CSV file is written in groups of 500 rows, not all or nothing; a retry completes it.

**Cloud SQL**: the same table as on AWS, from the same file. `src/backend/migrations-gcp/` has only the rights: `calc` and `ingest` select and insert, `history` only selects. Each workload signs in with a short-lived token of its Google account.

**Pod settings** (the chart sets them):

| Setting | Used by |
|---|---|
| `CLOUD_PROVIDER`, `GCP_PROJECT_ID`, `ENVIRONMENT`, `LOG_LEVEL`, `DATA_STORE` (`firestore` or `postgres`) | All |
| `FIRESTORE_DATABASE` | All, with `firestore` |
| `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `SSL_ROOT_CERT` | All, with `postgres` |
| `ALLOWED_ORIGIN`, `COGNITO_ISSUER`, `COGNITO_CLIENT_ID` | The five HTTP services |
| `CURSOR_KEY_SECRET_ID` | `history` |
| `INGEST_SUBSCRIPTION`, `INGEST_BUCKET` | `ingest` |
| `DB_USER_CALC`, `DB_USER_HISTORY`, `DB_USER_INGEST` | `migrate` |

**GitHub values**, by name. New secrets: `GCP_PROJECT_ID`, `GCP_PROJECT_NUMBER`, `GCP_WIF_PROVIDER` and, only during a test, `SMOKE_ID_TOKEN`. Shared with AWS: the secret `GITOPS_APP_PRIVATE_KEY` and the variables `COGNITO_USER_POOL_ID`, `COGNITO_APP_CLIENT_ID`, `GITOPS_APP_ID` and `CONFIG_REPOSITORY`. `DATA_STORE` and `IAC_TOOL` are only for AWS: on Google the store of each environment is fixed in `gcp/terraform/environments/<env>/env.hcl`.

| Workflow | Use |
|---|---|
| `gcp-ci.yml`, `gcp-custom-rules-scan.yml` | Quality gates of the Google files. The core stays in `ci.yml` |
| `gcp-deploy.yml` | Manual, `dev` only. `mode`: `preview`, `apply` or `release` |
| `gcp-destroy.yml` | Manual, `dev` only. `mode`: `list`, `disable` or `destroy` |

**Limits.** About 500 rows per second in Firestore, by its documentation; not measured. A file is processed for one hour at most. A failed message is tried again after 1 to 10 minutes, five times; then it waits 14 days in a separate subscription. A pod takes up to 210 seconds to stop, so that the load balancer stops sending requests to it first.

**Local checks**, without credentials:

```
bash gcp/scripts/ci_local.sh [scripts|chart|image|firestore|terraform]
```

## Local checks

Same commands as the CI, on Linux, from the repository root. Tools are listed in the script header. The Python job needs `TEST_DATABASE_URL` (a disposable PostgreSQL).

```
bash scripts/ci_local.sh [iac|python-core|chart|image|terraform]
```

`scripts/smoke_jwt.py` checks 401 without a token and 200 with one. The [load test](../scripts/loadtest/README.md) drives the autoscaler.
