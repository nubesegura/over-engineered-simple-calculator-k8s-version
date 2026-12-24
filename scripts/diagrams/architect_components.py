"""Components diagram of the calculator on the shared platform cluster (dev, DynamoDB data store).

Usage: python scripts/diagrams/architect_components.py <docs-dir> <html-dir> [--png]
DIAGRAM_ICONS_DIR must point to the official AWS architecture icon pack with its index.json.
"""

# drawio_lib is untyped:
# mypy: disable-error-code=no-untyped-call

import os
import sys

from drawio_lib import Diagram

W, H = 3000, 3010
d = Diagram("architect_components", W, H, cloud="aws", icons_dir=os.environ["DIAGRAM_ICONS_DIR"])
PG = "#5A6B86"

d.title_bar(
    "over-engineered calculator (Kubernetes) - AWS components (dev, us-east-2)",
    "Data store: DynamoDB. Orange box: stack of this repository. Grey dashed box: platform or another repository.",
)

# ---- containers ----
d.container("account", 470, 250, 2480, 2240, "AWS account (dev)", kind="account", title="bottom", align="right")
d.container("region", 500, 270, 2420, 2180, "Region us-east-2", kind="region", title="bottom")
d.container("vpc", 520, 640, 1390, 1150, "VPC (platform)", kind="vpc", title="bottom")
d.container("public", 540, 660, 1350, 180, "Public subnets", kind="subnet")
d.container("private", 540, 860, 1350, 890, "Private subnets", kind="subnet", title="bottom")
d.container("cluster", 760, 880, 1110, 760, "EKS cluster (platform)", kind="external", title="bottom")
d.container(
    "ns", 960, 910, 880, 570, "namespace calculator (chart/, released by Argo CD)", kind="stack", title="bottom"
)

d.container("s_security", 2080, 510, 440, 360, "security stack", kind="stack", title="bottom")
d.container("s_alarms", 2580, 660, 320, 230, "alarms stack", kind="stack", title="bottom")
d.container("s_database", 2080, 915, 440, 180, "database stack (reduced)", kind="stack", align="right")
d.container("s_history", 2080, 1115, 780, 180, "history stack (kept on destroy)", kind="stack", align="right")
d.container("s_storage", 2080, 1310, 780, 360, "storage stack", kind="stack", title="bottom")

d.container("x_delivery", 60, 140, 340, 320, "GitHub", kind="external", title="bottom")
d.container("x_edge", 60, 520, 340, 570, "Other repositories", kind="external", title="bottom")

# ---- outside the account ----
d.icon("repos", 230, 200, "git-repository-light", "user", "App repository and<br>nubesegura-gitops-dev")
d.icon("actions", 230, 380, "gear-light", "user", "GitHub Actions<br>Deploy DEV (OIDC)")
d.icon("r53", 230, 590, "route_53", "net", "Route 53 API name<br>(shared-resources)")
d.icon("client", 230, 750, "users-light", "user", "Web page / API client", lab="below")
d.icon("cognito", 230, 960, "cognito", "sec", "Cognito user pool<br>(webpage repository)")
d.icon("producer", 230, 1870, "client-light", "user", "CSV producer<br>(manual upload)")

# ---- delivery and control ----
d.icon("cfn", 720, 380, "cloudformation", "mgmt", "CloudFormation<br>app stacks", lab="right")
d.icon("ssm", 1060, 380, "ssm-parameter-store", "mgmt", "SSM Parameter Store<br>gitops-values", lab="right")
d.icon("ecr", 1420, 380, "elastic-container-registry", "compute", "ECR image<br>(registry stack)", lab="right")
d.icon("argo", 1790, 380, "elastic-kubernetes-service", "compute", "Argo CD managed<br>(platform)", lab="right")

# ---- VPC ----
d.icon("alblogs", 900, 560, "s3-bucket", "storage", "ALB access logs bucket<br>(account baseline)", lab="right")
d.icon(
    "alb",
    900,
    750,
    "elastic-load-balancing-application-load-balancer",
    "net",
    "App Load Balancer<br>(HTTPS, JWT check)",
    lab="right",
)
d.icon("nat", 1500, 750, "nat_gateway", "net", "NAT gateway (platform)<br>off 22:00-08:00 Panama", lab="right")
d.icon("codebuild", 650, 1000, "codebuild", "compute", "CodeBuild<br>(platform deploys)")

d.icon("history", 1520, 1000, "elastic-container-service-container-1", "compute", "history pod", lab="above")
d.icon("calc", 1520, 1180, "elastic-container-service-container-1", "compute", "add, sub, mul, div pods", lab="above")
d.icon("ingest", 1520, 1370, "elastic-container-service-container-1", "compute", "ingest worker pod", lab="above")

d.icon("node", 1020, 1545, "ec2-instance", "compute", "1 fixed node<br>(managed group)", lab="right")
d.icon("spot", 1310, 1545, "ec2-instances", "compute", "Karpenter nodes<br>Spot first", lab="right")
d.icon("lbc", 1620, 1545, "elastic-load-balancing", "net", "Load balancer<br>controller", lab="right")
d.icon("vpce_s3", 1420, 1690, "vpc-endpoints", "net", "S3 gateway<br>endpoint", lab="right")
d.icon("vpce_ddb", 1660, 1690, "vpc-endpoints", "net", "DynamoDB gateway<br>endpoint", lab="right")

# ---- application data services ----
d.icon(
    "email",
    2200,
    580,
    "simple-notification-service-email-notification",
    "integ",
    "Alert e-mail<br>subscription",
    lab="right",
)
d.icon("datakey", 2420, 600, "key-management-service", "sec", "App data key")
d.icon("sns", 2200, 760, "sns", "integ", "SNS alerts topic")
d.icon("alarms", 2740, 760, "cloudwatch-alarm", "mgmt", "11 CloudWatch alarms")
d.icon("secret", 2200, 1000, "secrets_manager", "sec", "Cursor key secret", lab="right")
d.icon("table", 2200, 1180, "dynamodb", "db", "History table<br>pk + sk, on demand", lab="right")
d.icon("hkey", 2600, 1180, "key-management-service", "sec", "History table key", lab="right")
d.icon("sqs", 2200, 1400, "sqs", "integ", "Ingest queue", lab="above")
d.icon("s3", 2700, 1400, "s3-bucket", "storage", "Ingestion bucket", lab="above")
d.icon("dlq", 2200, 1570, "simple-queue-service-queue", "integ", "Dead-letter queue", lab="right")

# ---- request path ----
d.edge("client", "r53", (1, 0.25), (1, 0.5), pts=[(330, 731), (330, 590)], num=1, kind="event")
d.edge("client", "alb", (1, 0.5), (0, 0.5), num=2)
d.edge("alb", "cognito", (0, 0.75), (1, 0.5), pts=[(440, 769), (440, 960)], num=3, kind="trust", lp=0.45)
d.edge("alb", "history", (0.25, 1), (0, 0.5), pts=[(881, 1000)], num=4)
d.edge("alb", "calc", (0.75, 1), (0, 0.5), pts=[(920, 1180)], num=4)
d.edge("alb", "alblogs", (0.5, 0), (0.5, 1), num=5, kind="replication")
# data: straight to the services (gateway endpoints and NAT are explained in the legend)
d.edge("history", "secret", (1, 0.5), (0, 0.5), num=6)
d.edge("history", "table", (1, 0.75), (0, 0.25), pts=[(1950, 1020), (1950, 1161)], num=7)
d.edge("calc", "table", (1, 0.5), (0, 0.5), num=8)
d.edge("producer", "s3", (1, 0.5), (1, 0.5), pts=[(2830, 1870), (2830, 1400)], num=9)
d.edge("s3", "sqs", (0, 0.5), (1, 0.5), num=10, kind="event")
d.edge("ingest", "sqs", (1, 0.8846), (0, 0.5), num=11)
d.edge("ingest", "s3", (0.5, 1), (0.5, 1), pts=[(1520, 1500), (1890, 1500), (1890, 1730), (2700, 1730)], num=12)
d.edge("ingest", "table", (1, 0.25), (0, 0.75), pts=[(2000, 1351), (2000, 1199)], num=13)
d.edge("sqs", "dlq", (0.5, 1), (0.5, 0), num=14, kind="event")
d.edge("ns", "sns", (1, 0.035), (0, 0.5), pts=[(1990, 930), (1990, 760)], num=15)
d.edge("alarms", "sns", (0, 0.5), (1, 0.5), num=16, kind="alert")
d.edge("sns", "email", (0.5, 0), (0.5, 1), num=17, kind="alert")
# delivery
d.edge("actions", "cfn", (1, 0.5), (0, 0.5), num=18, kind="control", lp=-0.45)
d.edge("actions", "ecr", (0.75, 0), (0.5, 0), pts=[(249, 300), (1420, 300)], num=19, kind="control")
d.edge("actions", "ssm", (0.9, 0), (0.5, 0), pts=[(261, 325), (1060, 325)], num=20, kind="control")
d.edge("actions", "repos", (0, 0.5), (0, 0.5), pts=[(110, 380), (110, 200)], num=21, kind="control")
d.edge("codebuild", "ssm", (0.5, 0), (0.5, 1), pts=[(650, 470), (1060, 470)], num=22, kind="control")
d.edge("codebuild", "cluster", (1, 0.5), (0, 0.1579), num=23, kind="control")
d.edge("argo", "repos", (0.5, 0), (1, 0.5), pts=[(1790, 200)], num=24, kind="control")
d.edge("argo", "ns", (0.75, 1), (0.9659, 0), num=25, kind="control")

# ---- postgres mode, optional ----
d.box(
    "pg",
    540,
    1950,
    2360,
    410,
    "PostgreSQL mode (DATA_STORE=postgres): postgres mode only, not deployed in dev",
    fill="#f6f7f9",
    stroke=PG,
    dashed=True,
    fcolor=PG,
)
d.icon("pg_pods", 720, 2070, "elastic-container-service-container-1", "compute", "API and ingest pods")
d.icon("pg_proxy", 1130, 2070, "rds-proxy-instance", "db", "RDS Proxy (TLS)<br>+ proxytarget stack")
d.icon("pg_rds", 1600, 2070, "rds", "db", "RDS PostgreSQL 17<br>(database stack)", lab="above")
d.icon("pg_rot", 2070, 2070, "lambda", "compute", "Rotation function<br>(rotation stack)")
d.icon("pg_secrets", 2560, 2070, "secrets_manager", "sec", "App and master<br>secrets")
d.icon(
    "pg_migrate",
    1130,
    2250,
    "elastic-container-service-container-1",
    "compute",
    "Migration job<br>(PreSync hook)",
    lab="left",
)
d.edge("pg_pods", "pg_proxy", (1, 0.5), (0, 0.5), num=26)
d.edge("pg_proxy", "pg_rds", (1, 0.5), (0, 0.5), num=27)
d.edge("pg_rot", "pg_rds", (0, 0.5), (1, 0.5), num=28)
d.edge("pg_rot", "pg_secrets", (1, 0.5), (0, 0.5), num=29)
d.edge("pg_migrate", "pg_rds", (1, 0.5), (0.5, 1), pts=[(1600, 2250)], num=30)

y = d.legend(
    40,
    2520,
    W - 80,
    [
        (None, "Request and data path (dev today)"),
        (1, "Client resolves the API name (record owned by shared-resources)"),
        (2, "HTTPS requests with the ID token to the load balancer of the application"),
        (3, "Load balancer validates the token with the keys of the user pool"),
        (4, "Valid requests to the pods, port 8443"),
        (5, "Access logs to the shared bucket of the account"),
        (6, "history reads the cursor signing key"),
        (7, "history queries the table (DynamoDB gateway endpoint)"),
        (8, "add, sub, mul, div write each calculation (same endpoint)"),
        (9, "CSV file uploaded to incoming/"),
        (10, "Object-created event to the queue"),
        (11, "Worker long-polls and deletes messages"),
        (12, "Worker reads incoming/, writes processed/, rejected/, reports/ (S3 endpoint)"),
        (13, "Worker writes the rows to the table (DynamoDB endpoint)"),
        (14, "After 3 receives the message moves to the dead-letter queue"),
        (15, "Pods publish error alerts"),
        (16, "Alarms notify the topic"),
        (17, "E-mail to the confirmed subscription"),
        (18, "Delivery: GitHub Actions deploys the stacks of this repository"),
        (19, "Builds the arm64 image and pushes it by digest; the nodes pull it"),
        (20, "Publishes the chart values"),
        (21, "Records the release (release.yaml)"),
        (22, "register-app of the platform reads the published values"),
        (23, "and applies the Application of the calculator to the cluster"),
        (24, "Argo CD reads the release record and the chart"),
        (25, "and syncs the namespace (prune, self-heal)"),
        (None, "PostgreSQL mode (not deployed in dev)"),
        ((26, 27), "Pods connect to the database through the proxy"),
        ((28, 29), "Alternating-user rotation of the secrets"),
        (30, "Schema migration, direct to the instance"),
    ],
    notes=[
        "Traffic to SNS, SQS, Secrets Manager and ECR leaves through the NAT gateway; while it is off (night) those "
        "calls are not available. S3 and DynamoDB use gateway endpoints.",
        "One IAM role per workload through EKS Pod Identity: calc and history (identity stack), "
        "ingest (storage stack). "
        "The network stack still holds the database, proxy and rotation security groups.",
        "Not drawn: platform keys, topic, alarms, internet gateway, bastion (disabled), KMS and log wiring, "
        "prod and the "
        "Terraform path (not deployed).",
    ],
    semantics=False,
)
if y > H:
    raise SystemExit(f"legend ends at {y}, below the canvas")

base = "architect_components"
d.write(sys.argv[1], base, html_dir=sys.argv[2], png=f"{sys.argv[2]}/{base}.png" if "--png" in sys.argv else False)
