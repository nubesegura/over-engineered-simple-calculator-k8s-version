"""Layers diagram of the calculator on the shared platform cluster (dev, DynamoDB data store).

Usage: python scripts/diagrams/architect_layers.py <docs-dir> <html-dir> [--png]
"""

# drawio_lib is untyped:
# mypy: disable-error-code=no-untyped-call

import sys

from drawio_lib import Diagram

W, H = 3000, 2000
d = Diagram("architect_layers", W, H, cloud="aws")
PG = "#5A6B86"
C1, C2, C3, C4, C5 = 380, 920, 1460, 2000, 2540
BW, BH = 400, 100

d.title_bar(
    "over-engineered calculator (Kubernetes) - layers (dev, DynamoDB)",
    "White box with solid border: this repository. Grey dashed box: platform or another repository.",
)

client = d.lane("l_client", 130, 180, "Client", "user")
edge = d.lane("l_edge", 330, 180, "Edge and identity", "net")
comp = d.lane("l_comp", 530, 180, "Compute<br>(EKS pods)", "compute")
data = d.lane("l_data", 730, 220, "Data and<br>messaging", "db")
dlv = d.lane("l_dlv", 970, 180, "Delivery and<br>monitoring", "integ")
plat = d.lane("l_plat", 1170, 180, "Platform<br>(shared)", "mgmt")
d.lane("l_pg", 1370, 180, "PostgreSQL mode<br>postgres mode only,<br>not deployed in dev", PG)

# client
d.node("web", C2, 170, BW, BH, "Web page / API client", "Sends the ID token", stroke=client, dashed=True)
d.node("producer", C4, 170, BW, BH, "CSV producer", "Uploads files by hand", stroke=client, dashed=True)
d.node("mail", C5, 170, BW, BH, "Alert recipient", "Confirmed e-mail subscription", stroke=client, dashed=True)
# edge
d.node("cognito", C1, 370, BW, BH, "Cognito user pool", "Webpage repository; token keys", stroke=edge, dashed=True)
d.node("alb", C2, 370, BW, BH, "Application Load Balancer", "HTTPS, JWT check, API routes", stroke=edge)
# compute
d.node("history", C1, 570, BW, BH, "history", "Reads and pages the history", stroke=comp)
d.node("calc", C2, 570, BW, BH, "add, sub, mul, div", "Calculate and store", stroke=comp)
d.node("ingest", C3, 570, BW, BH, "ingest worker", "Processes CSV files", stroke=comp)
# data
d.node("secret", C1, 790, BW, BH, "Secrets Manager", "Cursor signing key", stroke=data)
d.node("table", C2, 790, BW, BH, "DynamoDB history table", "Own KMS key; kept on destroy", stroke=data)
d.node("sqs", C3, 790, BW, BH, "SQS ingest queue", "Dead-letter queue after 3 receives", stroke=data)
d.node("s3", C4, 790, BW, BH, "S3 ingestion bucket", "incoming/, processed/, reports/", stroke=data)
d.node("sns", C5, 790, BW, BH, "SNS alerts topic", "Errors and alarms", stroke=data)
# delivery and monitoring
d.node("cfn", C1, 1010, BW, BH, "CloudFormation and ECR", "App stacks; arm64 image by digest", stroke=dlv)
d.node("gha", C2, 1010, BW, BH, "GitHub Actions", "Deploy DEV with OIDC", stroke=dlv)
d.node(
    "config", C3, 1010, BW, BH, "Configuration repository", "Release record: digest and commit", stroke=dlv, dashed=True
)
d.node("argo", C4, 1010, BW, BH, "Argo CD (platform)", "Syncs the chart into the namespace", stroke=dlv, dashed=True)
d.node("alarms", C5, 1010, BW, BH, "CloudWatch alarms", "11: pods, ALB, queues, table", stroke=dlv)
# platform
d.node("vpc", C1, 1210, BW, BH, "VPC", "NAT off 22:00-08:00 Panama", stroke=plat, dashed=True)
d.node("eks", C2, 1210, BW, BH, "EKS cluster", "1 fixed node, Karpenter Spot", stroke=plat, dashed=True)
d.node(
    "addons", C3, 1210, BW, BH, "Controller and CodeBuild", "Load balancer; app registration", stroke=plat, dashed=True
)
d.node("endpoints", C4, 1210, BW, BH, "Gateway endpoints", "S3 and DynamoDB, no NAT", stroke=plat, dashed=True)
d.node("baseline", C5, 1210, BW, BH, "Account baseline", "ALB access logs bucket", stroke=plat, dashed=True)
# postgres mode
for cid, x, name, role in (
    ("pg_job", C1, "Migration job", "Schema, direct to the instance"),
    ("pg_db", C2, "RDS PostgreSQL 17", "Replaces the history table"),
    ("pg_proxy", C3, "RDS Proxy", "TLS; the pods connect here"),
    ("pg_rot", C4, "Rotation function", "Alternating users, every 3 days"),
    ("pg_sec", C5, "App and master secrets", "Secrets Manager"),
):
    d.node(cid, x, 1410, BW, BH, name, role, stroke=PG, dashed=True, fill="#f6f7f9")

DOWN, UP = ((0.5, 1), (0.5, 0)), ((0.5, 0), (0.5, 1))
RIGHT, LEFT = ((1, 0.5), (0, 0.5)), ((0, 0.5), (1, 0.5))
d.edge("web", "alb", *DOWN, num="auto")
d.edge("alb", "cognito", *LEFT, num="auto", kind="trust")
d.edge("alb", "calc", *DOWN, num="auto", lp=-0.3)
d.edge("alb", "history", (0.25, 1), (0.5, 0), pts=[(1020, 520), (580, 520)], num="auto")
d.edge("history", "secret", *DOWN, num="auto", lp=-0.3)
d.edge("history", "table", (0.75, 1), (0.25, 0), pts=[(680, 725), (1020, 725)], num="auto")
d.edge("calc", "table", *DOWN, num="auto", lp=-0.3)
d.edge("producer", "s3", *DOWN, num="auto")
d.edge("s3", "sqs", *LEFT, num="auto", kind="event")
d.edge("ingest", "sqs", *DOWN, num="auto", lp=-0.3)
d.edge("ingest", "s3", (1, 0.75), (0.25, 0), pts=[(2100, 645)], num="auto")
d.edge("ingest", "table", (0.25, 1), (0.75, 0), pts=[(1560, 725), (1220, 725)], num="auto")
d.edge("ingest", "sns", (1, 0.25), (0.25, 0), pts=[(2640, 595)], num="auto")
d.edge("alarms", "sns", *UP, num="auto", kind="alert", lp=0.45)
d.edge("sns", "mail", (0.75, 0), (0.75, 1), num="auto", kind="alert")
d.edge("gha", "cfn", *LEFT, num="auto", kind="control")
d.edge("gha", "config", *RIGHT, num="auto", kind="control")
d.edge("argo", "config", *LEFT, num="auto", kind="control")
y = d.legend(
    40,
    1590,
    W - 80,
    [
        (1, "HTTPS request with the ID token"),
        (2, "Token checked against the keys of the user pool"),
        (3, "Calculation routes to the operation pods"),
        (4, "History route to the history pod"),
        (5, "Cursor signing key"),
        (6, "History query"),
        (7, "Each calculation is stored"),
        (8, "CSV upload to incoming/"),
        (9, "Object-created event"),
        (10, "Worker long-polls the queue"),
        (11, "Worker reads the file and writes the results"),
        (12, "Worker stores the rows"),
        (13, "Error alerts (every workload publishes them)"),
        (14, "Alarms notify the topic"),
        (15, "Alert e-mail"),
        (16, "Deploys the app stacks and pushes the image"),
        (17, "Records the release"),
        (18, "Reads the release record, then syncs the pods"),
    ],
    notes=[
        "Not drawn: IAM roles (EKS Pod Identity), data key, logs, security groups, shared Route 53 name, prod and the "
        "Terraform path (not deployed).",
        "Resources, subnets and stacks: see architect_components.",
        "Solid arrow: synchronous call. Dashed arrow: event, trust or delivery. Red: alert path.",
    ],
    semantics=False,
)
if y > H:
    raise SystemExit(f"legend ends at {y}, below the canvas")

base = "architect_layers"
d.write(sys.argv[1], base, html_dir=sys.argv[2], png=f"{sys.argv[2]}/{base}.png" if "--png" in sys.argv else False)
