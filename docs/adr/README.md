# Architecture decision records

| ADR | Decision |
|---|---|
| [0001](0001-terraform-central-blocks.md) | Terraform as a second deployment path for dev |
| [0002](0002-dynamodb-second-store-in-dev.md) | DynamoDB as a second data store in dev |
| [0003](0003-google-cloud-one-core.md) | Google Cloud version with one shared core and Terraform (proposed) |
| [0004](0004-token-check-in-the-pods.md) | On Google Cloud the pods check the token (proposed) |

## Earlier decisions still in force

Taken before the platform and the application were split into two repositories.

| Decision | Reason |
|---|---|
| The image trusts the RDS certificate bundle and the Amazon roots (pinned by hash), with `verify-full` | The proxy and the instance use different authorities |
| One network policy per workload, after a default deny | A shared rule gives every pod what any pod needs |
| API pods accept traffic only from the load balancer subnets | The token is checked only at the load balancer |
| The load balancer validates the token; a second Ingress serves the preflight | No token code in the pods; browsers send `OPTIONS` without a token |
| One alert per error type every 5 minutes (`ALERT_THROTTLE_SECONDS`) | An outage would send one e-mail per request |
| CSV rows are saved in batches (`INGEST_BATCH_SIZE`, 500) | One write per row is too slow for a large file |
| Every database and AWS call has a short timeout | A slow dependency must not hold the service |
| One image for all workloads, deployed by digest | Fewer builds, and the reviewed image is the one that runs |
