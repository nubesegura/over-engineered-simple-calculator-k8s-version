# Runbook of the Google Cloud version

**Nothing here has been run against Google Cloud.** This version is built and tested only on a local computer, with simulated services. On 2026-12-24 the commands were compared with the online reference of each tool; those marked **not confirmed** are not described there as used here. Section 9 says what is proven.

The version that is live is the one on AWS: its runbook is in [technical.md](technical.md#runbook). The examples use `dev`, from the folder of this repository. The workflows refuse `prod`.

## 1. Before the first deployment

- The Google baseline and the Google platform are deployed, each with the runbook of its own repository. They publish their contracts, and the calculator is in both: in the trusted repositories of the baseline and in the registration list of the platform.
- Every source of a shared Terraform block names a release tag: `bash gcp/scripts/source_guard.sh` passes.
- The workflow files are in the default branch of the repository: GitHub starts a manual workflow only then. The runs themselves use `develop`.
- The configuration repository accepts the folder `apps/calculator-gke` in its own checks.
- The [cost estimate](cost-estimate-gcp.md) is read and accepted. The deployment stops if that file is missing.
- The owner accepts the differences with AWS listed in the [functional document](functional.md).

### Values in GitHub

All of them go in the environment `dev`, the same one that the AWS version uses. Its name is part of the sign-in.

| Name | Kind | New | Value |
|---|---|---|---|
| `GCP_PROJECT_ID` | Secret | Yes | Project id |
| `GCP_PROJECT_NUMBER` | Secret | Yes | Project number |
| `GCP_WIF_PROVIDER` | Secret | Yes | Full name of the GitHub provider, an output of the baseline |
| `SMOKE_ID_TOKEN` | Secret | Optional | ID token of a temporary user; only during a release (section 2) |
| `GITOPS_APP_PRIVATE_KEY` | Secret | No | Key of the GitHub App that writes the release record |
| `GITOPS_APP_ID` | Variable | No | Id of that App |
| `CONFIG_REPOSITORY` | Variable | No | Name of the configuration repository |
| `COGNITO_USER_POOL_ID` | Variable | No | The same users as on AWS |
| `COGNITO_APP_CLIENT_ID` | Variable | No | The same application as on AWS |
| `CHECKOV_RULES_READ_TOKEN` | Secret **of the repository** | No | For the custom rules scan: token that only reads the rules |

```bash
gh secret set GCP_PROJECT_ID --env dev     # asks for the value; repeat for each new secret
```

There is no key of a Google account anywhere: each run exchanges its GitHub identity for a credential of short life.

## 2. Deploy

Workflow `gcp-deploy.yml`, always by hand and from `develop`, one `mode` per run.

| `mode` | What it does |
|---|---|
| `preview` | Shows the changes of each unit, changes nothing, saves its plans and prints `preview_run` and `plan_digest` |
| `apply` | Applies exactly the plans of that preview, if the commit is the same |
| `release` | Runs the checks, publishes the image, waits for its scan, records the release and checks the entrance |

### Infrastructure

```bash
gh workflow run gcp-deploy.yml --ref develop -f environment=dev -f mode=preview
# read the summary of the run: changes of each unit, preview_run and plan_digest
gh workflow run gcp-deploy.yml --ref develop -f environment=dev -f mode=apply \
  -f preview_run=<PREVIEW_RUN> -f plan_digest=<PLAN_DIGEST>
```

**The first time it takes three rounds** of preview and apply, because a unit waits until the ones it needs exist:

| Round | Units |
|---|---|
| 1 | `security`, `registry`, `identity`, `history` |
| 2 | `cursor`, `storage` |
| 3 | `values`, `alarms` |

Go on until no unit says `waits for`. A last preview must say `no changes` in every unit. A new commit between the preview and the apply invalidates the preview. Only the plans of the last preview are kept, in the state bucket under `<REPOSITORY>/dev/_plans/`. A new preview deletes the previous plans: apply one before you ask for the next.

### Registration and first release

1. Check that the DNS record of the host points to the address of the entrance and that the certificate is active. Both belong to the runbook of the platform.
2. In the platform repository, preview and register `calculator`. It needs the unit `values` applied.

   The run ends when the registration is synchronized. The first time it shows a notice that the application has no release yet: that is normal.
3. Release:

   ```bash
   gh workflow run gcp-deploy.yml --ref develop -f environment=dev -f mode=release
   ```

The job **Check the entrance** waits about 15 minutes for the route. If only that job failed, correct the cause and repeat it:

```bash
gh run rerun <RUN_ID> --failed
```

**Later releases** are only step 3: Argo CD sees the new record and deploys it. Register again only if the published values change.

**After every release, look at the pods.** The last job cannot tell which release answered it: the previous pods may still be serving. The new ones must be `Running` and ready, and show the digest of the run:

```bash
kubectl get pods -n calculator
kubectl describe pod <POD> -n calculator
```

A release also runs the common checks of the code (`ci.yml`), so it spends those minutes too.

### Release with a full test

Without `SMOKE_ID_TOKEN` the last job proves only that a request without a token gets 401, and it warns that the rest is not proven. With it, the job also reads the history, runs the four operations and sends a CSV file with one row. That row and the four calculations stay in the history.

1. Create a temporary Cognito user and get its **ID token**.
2. Store the token, start the release, and delete both the token and the user at the end:

   ```bash
   gh secret set SMOKE_ID_TOKEN --env dev
   gh secret delete SMOKE_ID_TOKEN --env dev
   ```

The token must still be valid when the last job starts, and the checks and the image come before. Cognito allows a life between 5 minutes and 1 day, set in the application client. If it expired, store a new one and repeat the failed job.

### When the scan stops the release

A critical or high finding **that has a fix** stops the release. Update the package or the base image. If the owner accepts the finding, name it:

```bash
gh workflow run gcp-deploy.yml --ref develop -f environment=dev -f mode=release -f accepted_findings=<NAME>,<NAME>
```

## 3. Go back to an earlier release

Revert the commit of the release in the configuration repository. Argo CD returns to the previous image and chart by itself.

```bash
git revert <COMMIT>          # for a merge commit: git revert -m 1 <MERGE_COMMIT>
```

**Limit:** the registry keeps the 10 newest images and deletes the others after 30 days. A release that is older than both has no image: make a new release from the old code instead.

A bad change of the infrastructure is reverted in `develop`, with a new preview and apply.

## 4. Look at the application

Connect to the cluster with the runbook of the platform. The access of the operator reads objects and logs, but not secrets. `kubectl logs` is refused: use Cloud Logging, which also keeps the lines of pods that no longer exist (30 days in `dev`, 90 in `prod`).

```bash
kubectl get pods -n calculator
kubectl get events -n calculator
gcloud logging read 'resource.type="k8s_container" AND resource.labels.namespace_name="calculator" AND severity>=ERROR' \
  --limit=20 --freshness=1h
```

**Find a failed request.** The error answer has a `request_id`:

```bash
gcloud logging read 'resource.type="k8s_container" AND resource.labels.namespace_name="calculator" AND jsonPayload.correlation_id="<REQUEST_ID>"' \
  --freshness=7d
```

**Load a CSV file.** The rules of the file are in [functional.md](functional.md#csv-upload). These commands, and the ones for the queue in section 5, need more rights than the ones of the operator: use the sign-in of the owner.

```bash
gcloud storage cp <FILE>.csv gs://<INGEST_BUCKET>/incoming/<FILE>.csv
gcloud storage ls "gs://<INGEST_BUCKET>/**"
```

`<INGEST_BUCKET>` is `bckt-uscentral1-oecalc-gke-ingest-<PROJECT_NUMBER>-dev`.

## 5. Alerts

They arrive at the e-mail address of the baseline. Each one is called `alrm-uscentral1-oecalc-gke-<name>-<env>`, and the titles below are that `<name>`. Start with section 4.

### pods-unavailable

A part of the calculator (`add`, `sub`, `mul`, `div`, `history` or `ingest`) has had no available pod for 5 minutes.

1. `kubectl get pods -n calculator`, and `kubectl describe pod <POD> -n calculator` for the one that fails.
2. `ImagePullBackOff`: the image of the release does not exist any more, or the nodes cannot read the registry.
3. The pod starts and stops: read its log. A missing setting is named there. `history` also stops if it cannot read its cursor key.
4. `Pending`: there is no node of the Arm class yet, or the quota of the namespace is full. The events say which.
5. If it began with a release, go back to the earlier one (section 3).

### load-balancer-5xx

The load balancer gave 5 or more server errors in 5 minutes.

1. Look for `internal-error` alerts at the same time, and for the errors in the log.
2. A 503 with the code `SERVICE_UNAVAILABLE` comes from the pod: it cannot read the signing keys of Cognito and has no valid copy. Look for `The signing keys could not be read`.
3. A 502 or 503 without our JSON comes from the load balancer: the pods are not ready.

### ingest-dead-letter

A CSV file failed in every attempt. Its message waits in a separate subscription, 14 days at most. The file is still in `incoming/`, where it is deleted after 30 days.

1. See which file it is. This does not remove the message, which comes back later:

   ```bash
   gcloud pubsub subscriptions pull sub-uscentral1-oecalc-gke-ingest-dlq-dev --limit=10 --format=json
   ```

   The name is in the attribute `objectId`. **Not confirmed:** the reference does not describe the format of the output.
2. Find the cause in the log of `ingest` and correct it. It is almost never the content: a wrong file goes to `rejected/`, not here.
3. Send the file again. The rows that were already saved are not repeated:

   ```bash
   gcloud storage cp gs://<INGEST_BUCKET>/incoming/<FILE>.csv <FILE>.csv
   gcloud storage cp <FILE>.csv gs://<INGEST_BUCKET>/incoming/<FILE>.csv
   ```

4. When the file is in `processed/`, empty the subscription. The alert closes only then:

   ```bash
   gcloud pubsub subscriptions pull sub-uscentral1-oecalc-gke-ingest-dlq-dev --limit=10 --auto-ack
   ```

   This confirms every message that it returns, also those of other files: send them again first.

### ingest-delay

The oldest message has waited more than 15 minutes.

1. Check that the pod of `ingest` runs. It processes one file at a time, so several large files make a queue and the alert closes by itself.
2. A failed message waits between 1 and 10 minutes before the next attempt: read the errors of `ingest`.

### internal-error

The application wrote an alert. The e-mail names the type and the service; there is at most one every 5 minutes, so one e-mail can hide other errors. See all of them:

```bash
gcloud logging read 'resource.type="k8s_container" AND resource.labels.namespace_name="calculator" AND jsonPayload.event="internal_error"' \
  --limit=20 --freshness=1h
```

| `error_type` | Meaning |
|---|---|
| `FileRejected` | A CSV file went to `rejected/`. The reason is in `reports/<name>.csv.txt` |
| `HostileObjectKey` | An object of `incoming/` has a name that is not allowed. It was ignored: delete it |
| `TokenKeysUnavailableError` | The signing keys of Cognito cannot be read. Requests get 503 until they can |
| `InfrastructureError` | The data store, a secret or the file storage failed |
| Any other | A defect. The log line with the same `correlation_id` has the place in the code |

### firestore-errors

Only `dev`. Firestore refused or failed 5 or more requests in 5 minutes. A calculation that is sent twice is not counted.

1. `gcloud firestore databases describe --database=fs-uscentral1-oecalc-gke-history-dev`: the database must exist.
2. The type of the error is in the log. `PermissionDenied` points to the rights that the baseline gives; `ResourceExhausted`, to a quota.
3. A short failure needs nothing: each request is tried again, and a CSV file continues where it stopped.

### Alerts of the database

Only `prod`, which has never been deployed. `gcloud sql instances describe sql-uscentral1-oecalc-gke-prod` shows the state of the instance.

| Alert | What to check |
|---|---|
| `database-down` | State of the instance, maintenance (Sunday 07:00 UTC), change of zone |
| `database-connections` | Over 80. Twelve pods with 5 connections each use 60: look for more pods than expected |
| `database-cpu`, `database-memory` | Load over 15 minutes. The size of the instance is in the unit `database` |
| `database-disk` | The disk grows by itself: find out why it did not |

## 6. A failed run

| Where it stopped | What to do |
|---|---|
| `Check the request` | Nothing was touched. The message names the cause: environment, branch, missing preview values, or a shared block without a tag |
| `... contract.json` missing or of another environment | Deploy the baseline or the platform, or check the project number |
| `waits for ...` | It is not an error: apply, then make a new preview |
| `protected resource: ...` | The plan deletes or replaces a data store, a key, a bucket, a secret or the registry. Do not go around the guard: correct the code |
| Apply | The units marked `applied:` are done, and the one that failed may be half done. The saved plans are gone: make a new preview and apply it |
| `the scan did not finish in time` | Run the release again |
| `Check the entrance` | Look at the DNS record, the certificate and the registration, then at `pods-unavailable` in section 5 |

**Work by hand** on one unit, for the cases below. Sign in and prepare the terminal:

```bash
gcloud auth application-default login
export GCP_PROJECT_ID=<PROJECT_ID> GCP_PROJECT_NUMBER=<PROJECT_NUMBER>
export USER_PROJECT_OVERRIDE=true GOOGLE_BILLING_PROJECT=<PROJECT_ID>
unit() { (cd "gcp/terraform/environments/dev/$1" && shift && terragrunt run -- "$@"); }
```

The unit `values` also needs `COGNITO_USER_POOL_ID` and `COGNITO_APP_CLIENT_ID`. At the end, close the session with `gcloud auth application-default revoke`.

**Locked state.** First check that no other run is active. Then `unit <UNIT> force-unlock <LOCK_ID>`, with the id that the error shows as `ID`.

## 7. Remove `dev`

The platform must still be deployed: the removal reads its contract and asks its entrance. The order matters.

1. **See what would be removed.** This deletes nothing, and prints `preview_run` and `plan_digest`:

   ```bash
   gh workflow run gcp-destroy.yml --ref develop -f environment=dev -f mode=list
   ```

2. **Switch the release off.** The run waits until the entrance does not serve the calculator: it has no route (404, three times in a row), or the TLS handshake is refused while port 80 redirects, as without an active certificate (20 times in a row, some 5 minutes). Any other answer restarts the count, and any other failure to connect ends in a stopped run:

   ```bash
   gh workflow run gcp-destroy.yml --ref develop -f environment=dev -f mode=disable \
     -f confirm=over-engineered-simple-calculator-k8s-version
   ```

3. **Remove the registration** of `calculator`, with the workflow of the platform repository. Finish it before the next step.
4. **Remove the resources**, from the same commit as the list:

   ```bash
   gh workflow run gcp-destroy.yml --ref develop -f environment=dev -f mode=destroy \
     -f confirm=over-engineered-simple-calculator-k8s-version -f preview_run=<PREVIEW_RUN> -f plan_digest=<PLAN_DIGEST>
   ```

It deletes the uploaded CSV files, the images, the queue, the cursor key and the alerts. If it stops halfway, make a new list and repeat: it skips what is already gone. The AWS version, the platform and the other applications are not touched.

The last step names what is left. `LEFTOVER` needs a look: it can cost money. `NOT CHECKED` means that the account could not read that kind; look at it yourself.

**What stays**

| Item | Why | Cost |
|---|---|---|
| Firestore database with the history | On purpose, as on AWS. The next deployment uses it again | Per GiB, with its recovery copies; not priced |
| Key ring and its key | Google never deletes a key ring | About 0.06 USD a month per key version |
| Deleted CSV files, 7 days | Recovery period of the bucket | Their storage |
| Terraform state files of this repository | The units `security` and `history` still exist | Almost nothing |

The DNS record of the host is outside Google Cloud: see the runbook of the platform.

### Delete the history too

**This cannot be undone.** Do it only after the removal above, and only if nobody needs the history. Read the name before you answer yes.

```bash
gcloud firestore databases describe --database=fs-uscentral1-oecalc-gke-history-dev
gcloud firestore databases update --database=fs-uscentral1-oecalc-gke-history-dev --no-delete-protection
gcloud firestore databases delete --database=fs-uscentral1-oecalc-gke-history-dev
```

Terraform and the workflows always refuse this, on purpose. Its state still names the database; delete that file, so that the next deployment creates a new one:

```bash
gcloud storage rm "gs://bckt-uscentral1-baseline-tfstate-<PROJECT_NUMBER>-dev/over-engineered-simple-calculator-k8s-version/dev/history/default.tfstate"
```

Google keeps the name reserved for about 5 minutes. **Not confirmed:** the deployment after this.

### If the baseline goes too

The removal of the baseline **refuses to run while any Terraform state file of this repository exists**, and the files stay after the removal above, even the empty ones. When `dev` is removed and the baseline is next, delete them with your personal sign-in. The first command only lists them:

```bash
gcloud storage ls "gs://bckt-uscentral1-baseline-tfstate-<PROJECT_NUMBER>-dev/over-engineered-simple-calculator-k8s-version/dev/**"
gcloud storage rm "gs://bckt-uscentral1-baseline-tfstate-<PROJECT_NUMBER>-dev/over-engineered-simple-calculator-k8s-version/dev/**"
```

After this, Terraform no longer knows the key ring, the key and the history, which still exist in the project. To build again you must import them (section 8). Do not do it if you only want to remove the calculator.

## 8. Build again

**If the state files are still there,** repeat section 2. The history comes back with its rows. The cursor key is new, so a page cursor from before is rejected.

**If you deleted the state files,** prepare the terminal as in "Work by hand" of section 6 and import what was kept, before the first preview:

```bash
RING="projects/$GCP_PROJECT_ID/locations/us-central1/keyRings/kr-uscentral1-oecalc-dev"
unit security import module.keys.google_kms_key_ring.this "$RING"
unit security import 'module.keys.google_kms_crypto_key.this["data"]' "$RING/cryptoKeys/data"
unit history import google_firestore_database.this \
  "projects/$GCP_PROJECT_ID/databases/fs-uscentral1-oecalc-gke-history-dev"      # only if you kept the history
```

The format of the ids is documented. **Not confirmed:** the import through Terragrunt, and the plan after it. The next preview must not create or replace any of the three; if it does, do not apply it.

## 9. What is proven and what is not

**Proven locally:** the business rules and the API, with the same tests as on AWS; the token check, with keys made by the tests; the Firestore history, against the official emulator; the PostgreSQL migration, on a disposable database; the chart, and that the AWS chart renders exactly as before; the Terraform units, with simulated providers.

**Not proven yet:** everything that needs a real Google Cloud project. This version was never deployed.
