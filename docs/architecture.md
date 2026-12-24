# Architecture

Diagrams: [layers](architect_layers.png) ([source](architect_layers.drawio)) and [components](architect_components.png) ([source](architect_components.drawio)).

`dev` runs on CloudFormation with DynamoDB as the data store. `prod` is defined but has never been deployed.

## Platform and application

| Owner | Parts |
|---|---|
| Platform repository | VPC, subnets, NAT, gateway endpoints, EKS cluster and nodes, Argo CD, load balancer controller, ingress class, namespace |
| This repository | Application stacks, Helm chart, image, pod identities, application load balancer (created from its Ingress) |

Platform values arrive as SSM parameters `/platform/<env>/...`. This repository publishes its load balancer address in `/oecalc/<env>/api-backends/eks/` and its chart values in `/oecalc/<env>/gitops-values/`. It reads the API certificate from `/oecalc/<env>/api-certificate-arn` and the user pool from GitHub variables. The release is recorded in the configuration repository (`nubesegura-gitops-<env>`).

## Request flow

1. The internet-facing load balancer validates the token and forwards over HTTPS to the pod of the route.
2. The pod computes and saves in the data store.
3. A CSV file in `incoming/` sends an event to the queue. The `ingest` pod reads the file and saves its rows.

## Data store modes

| | `postgres` (default, and `prod`) | `dynamodb` (`dev` only) |
|---|---|---|
| Store | RDS PostgreSQL 17 behind RDS Proxy | DynamoDB table with its own key |
| Credentials | Secrets, rotated | Pod identity only |
| Migration job, rotation | Yes | No |

## Resource inventory

Names are `<type>-useast2-oecalc-eks[-<part>]-<env>`. Stacks are `stk-useast2-oecalc-eks-<unit>-<env>`, listed in deploy order. "pg" means present only with PostgreSQL, "ddb" only with DynamoDB.

| Stack | Resources | Names | When |
|---|---|---|---|
| security | Data key and alias; alerts topic, policy, e-mail subscription; 3 SSM parameters | `alias/kms-...-<env>`, `sns-...-alerts-<env>` | both |
| network | Security groups for database, proxy and rotation, their rules; 3 SSM parameters | `sgp-...-{db,proxy,rotation}-<env>` | both |
| registry | Image repository (immutable tags, scan on push, keeps 10) | `ecr-...-<env>` | both |
| history | Table and its key and alias; kept stack | `tb-...-history-<env>`, `alias/kms-...-history-<env>` | ddb |
| database | Cursor secret and its policy; 3 SSM parameters | `sm-...-cursor-<env>` | both |
| database | Subnet group, parameter group (TLS), instance (`db.t4g.micro`, 20 GB), application secret, secret policies, proxy, proxy role and log group, 2 more SSM parameters | `rds-...`, `rdsp-...`, `sm-...-app-<env>` | pg |
| rotation | Rotation function, role, log group, permission, 2 schedules, errors alarm | `fnc-...-db-rotation-<env>` | pg |
| identity | Roles, policies and pod identity associations for `calc` and `history` | `iamr-...-{calc,history}-<env>` | both |
| identity | Role, policy and association for `migrate` | `iamr-...-migrate-<env>` | pg |
| storage | Ingestion bucket and policy; queue and dead-letter queue with policies; `ingest` role, policy and association | `bckt-...-ingest-<account-id>-<env>`, `sqs-...-ingest[-dlq]-<env>` | both |
| proxytarget | Proxy target group (instance registration) | - | pg |
| alarms | 5 healthy hosts, 2 load balancer 5XX, 2 queue | `alm-...` | both |
| alarms | 4 database, 2 proxy | `alm-...-{rds,proxy}-*` | pg |
| alarms | 2 table throttles | `alm-...-history-{read,write}-throttles-<env>` | ddb |

Alarm count in `dev`: 11 with DynamoDB. With PostgreSQL, 16 including the rotation alarm, plus 2 once the table exists.

Changes in place with DynamoDB: table and key permissions for `calc`, `history` and `ingest`; queue visibility 900 seconds instead of 300. The `database` stack keeps 5 resources.

Outside the stacks: image, SSM parameters of chart values and load balancer address, and the load balancer, listeners and target groups that the controller creates.

In the cluster: namespace (platform), 5 Deployments and Services, the `ingest` Deployment, HorizontalPodAutoscalers, service accounts, network policies, 2 Ingress objects and, with PostgreSQL, the migration job.

| Difference | `dev` | `prod` (never deployed) |
|---|---|---|
| Database | Single zone, 1 day of backups, deleted with the stack | Multi-AZ, 15 days, deletion protection, final snapshot, log export |
| Data key, secrets, bucket | Deleted with the stack | Retained |
| Log retention | 14 days | 90 days |
| Web application firewall | No | Required |
| Minimum replicas | 1 | 2 |
| File retention | 30 days | 30 to 365 days |

## Security

- Token validation at the load balancer; TLS to the pods.
- Default-deny network policy; each workload opens only what it uses, and only the load balancer subnets reach the API pods.
- Non-root containers with a read-only root filesystem; the namespace enforces the restricted Pod Security level.
- One identity per workload, limited to its secrets, table action, queue and bucket prefixes.
- Encryption with customer managed keys; TLS-only policies on bucket, queues, topic and secrets.
- The image is deployed by digest.
- The history table has deletion protection and point-in-time recovery.
- GitHub reaches AWS with OIDC.

## Google Cloud version

Built and tested only locally, **never deployed**. The diagrams above show AWS only. The code is in `gcp/`; see [ADR 0003](adr/0003-google-cloud-one-core.md) and [ADR 0004](adr/0004-token-check-in-the-pods.md).

| Owner | Parts |
|---|---|
| Google baseline repository | Project, Terraform state, contract bucket, trust of GitHub, every account and custom role, e-mail channel of the alerts |
| Google platform repository | Network, NAT, GKE Autopilot cluster, Argo CD, public entrance with its certificate, namespace and quota |
| This repository | The units below, `gcp/chart`, the Google image |

Values travel as private JSON objects in the contract bucket: this repository reads the contracts of the other two and publishes `apps/calculator/gitops-values.json`. The release is recorded in `apps/calculator-gke` of the configuration repository.

### Request flow

1. The shared load balancer receives HTTPS on the host of the calculator and forwards it, also over HTTPS, to the pod of the route.
2. The pod checks the Cognito token, computes and saves in the data store.
3. A CSV file in `incoming/` sends an event to Pub/Sub. The `ingest` pod reads the file and saves its rows.

### AWS and Google

| Part | AWS | Google Cloud |
|---|---|---|
| Region | `us-east-2` | `us-central1` |
| Cluster | EKS | GKE Autopilot, Arm nodes |
| Token check | Load balancer | Pods |
| History in `dev` / `prod` | DynamoDB / RDS PostgreSQL behind a proxy | Firestore / Cloud SQL PostgreSQL 17, two zones, private address |
| Database sign-in | Secrets, rotated | Token of the account of each workload, no password |
| Files and queue | S3, SQS with dead-letter queue | Cloud Storage, Pub/Sub with dead-letter topic |
| Identity of the pods | EKS Pod Identity | Workload Identity, one account per workload |
| Alerts | CloudWatch and SNS | Cloud Monitoring and a log-based alert |
| Tool | CloudFormation and SAM | Terraform with Terragrunt |

### Units

Names are `<type>-uscentral1-oecalc-gke[-<part>]-<env>`, except the key ring, `kr-uscentral1-oecalc-<env>`, and the secret, which has no region. In deploy order:

| Unit | Resources | When | On removal |
|---|---|---|---|
| `security` | Key ring and key `data`, for files, cursor secret and Cloud SQL | both | **Kept** |
| `registry` | Image repository: immutable tags, scan, keeps the 10 newest images | both | Deleted |
| `identity` | Links from the Kubernetes accounts to the Google accounts | both | Deleted |
| `history` | Firestore database, with deletion protection and point-in-time recovery | `dev` | **Kept** |
| `database` | Cloud SQL instance, database, users and private DNS name | `prod` | No pipeline removes `prod` |
| `cursor` | Secret with the key of the history cursor | both | Deleted |
| `storage` | Ingestion bucket, topic, subscription, dead-letter topic and its subscription | both | Deleted |
| `values` | Values of the chart, published for the platform | both | Deleted |
| `alarms` | 5 common alerts; 1 of Firestore in `dev`, 5 of Cloud SQL in `prod` | both | Deleted |

### Security

- The pods accept traffic only from the ranges of the Google load balancers, and open only the database and public HTTPS.
- Non-root containers with a read-only root filesystem, as on AWS. The image goes by digest, and a serious finding with a fix stops the release.
- One account per workload, limited to its store, its secret, its subscription and its folders. No account key exists.
- The files, the cursor secret and Cloud SQL use a key of this environment. The `dev` history in Firestore is encrypted at rest by Google.
- In `prod`, the platform limits the requests per address before they reach the pods.

## Cost

About 1.45 USD per day for the calculator in `dev` with DynamoDB, without the platform. This is an estimate, not a bill.

The Google Cloud version, and its comparison with this one, are in [cost-estimate-gcp.md](cost-estimate-gcp.md).

## Decisions

See [adr/](adr/README.md).
