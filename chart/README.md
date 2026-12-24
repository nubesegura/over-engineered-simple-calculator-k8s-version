# calculator chart

Workloads, policies and the Ingress objects (own load balancer) of the calculator backend (release `calculator`, namespace `calculator`).
Deployed by Argo CD (the `calculator` Application renders it from the verified source archive at the recorded commit).

```
helm template calculator chart -f chart/values-dev.yaml --namespace calculator \
  --set-string image.repository=... --set-string image.digest=sha256:... \
  --set-string app.alertsTopicArn=... --set-string app.appSecretArn=... --set-string app.masterSecretArn=... \
  --set-string app.dbHost=... --set-string app.dbInstanceHost=... \
  --set-string ingress.certificateArn=... --set-string ingress.securityGroupId=... --set-string ingress.backendSecurityGroupId=... \
  --set-string auth.userPoolId=... --set-string auth.appClientId=...
```

With `--set-string app.dataStore=dynamodb --set-string app.historyTableName=...` (default: `postgres`), the four
`app.*Secret*` and `app.db*Host` values and `network.databaseCidrs` are not needed, and no migration object or port 5432
rule is rendered.

Prod also needs `ingress.wafAclArn` (the render stops without it). Tests: `python -m pytest chart/tests -q`
(render tests are skipped when `helm` is not on PATH).

## Notes

- **Load balancer settings.** Scheme, TLS policy, load balancer attributes (access logs, invalid header fields) and
  the tags come from the IngressClassParams of the platform class `alb-calculator`; the ingress guard refuses the
  matching annotations, so the chart sets none of them.

- **Namespace.** Helm cannot store the release in a namespace that does not exist, and `--create-namespace` creates one
  the release cannot adopt. Apply `helm template --show-only templates/namespace.yaml` (it carries the Helm ownership
  metadata) before `helm upgrade --install`; the release then adopts it. `namespace.create=false` skips it (Argo CD path: the namespace is created beforehand with its Pod Security labels).
- **Migration.** Three Argo CD PreSync hooks, all with delete policy `BeforeHookCreation` (kept between syncs):
  `templates/migrate-serviceaccount.yaml` (wave -2), `templates/migrate-networkpolicy.yaml` (wave -1, rendered whatever
  `migrate.enabled` says, selects only the migration pods) and `templates/migrate-job.yaml` (wave 0, one Job named
  `migrate-<migrate.runId>`, release revision when empty; `activeDeadlineSeconds` 100, no TTL, explicit requests and
  limits because the first sync runs before the ResourceQuota exists). None carries Helm ownership annotations. Plain
  `helm` ignores the hook annotations and renders the three objects as ordinary resources; `migrate.enabled=false`
  omits only the Job.
- **IngressGroup and authentication.** Two Ingress objects share one load balancer: the IngressClass `alb-<app>` of
  the platform fixes the group, so they carry no `group.name`. `jwt-validation` is read from the
  annotations of each Ingress and applied only to the rules of that Ingress (controller v3.6.0, annotation table:
  merge behaviour "N/A", not Exclusive), so one object can be authenticated and the other not. Annotations that
  configure the load balancer or listeners are Exclusive: both objects carry identical text. The objects carry no
  `group.order` (the ingress guard refuses it), so the controller orders their rules by namespace/name: the objects are
  named `calculator-a-preflight` and `calculator-b-api` so that the OPTIONS rules sort before the authenticated ones
  (a test asserts the order).
- **OPTIONS-only rule.** The unauthenticated Ingress adds `conditions.<service>` with `http-request-method` =
  `OPTIONS` for every service it routes to (the annotation name must equal the service name). The authenticated Ingress
  has no method condition, so every other method on the same paths hits `jwt-validation`; `pathType: Exact` leaves
  anything else to the listener default.
- **Default action.** No Ingress sets `spec.defaultBackend` (two would fail the group); the controller then builds a
  fixed response 404 for the listener by itself. HTTP 80 redirects to 443 (`ssl-redirect`).
- **Limitations.** `jwt-validation` works on HTTPS listeners only; a rejected token gets the ALB 401 which cannot be
  customised (gap G5). Each Ingress gets its own target group per service (10 target groups, 20 listener rules).
  The IngressClass admits only the namespaces of the application, and the ingress guard refuses `group.name`.
- **Network policy.** Default deny plus one policy per workload (`add`, `sub`, `mul`, `div`, `history`, `ingest`, `migrate`).
  The ALB (IP mode) connects from the addresses of its network interfaces, which no pod selector can name: the API pods
  accept ingress on 8443 only from the subnets of the load balancer (`network.albCidrs`), never from the whole VPC or the
  pod subnets, so a compromised pod cannot skip the JWT validation of the ALB. `ingest` and `migrate` accept no ingress.
  Each policy lists its own egress (DNS to CoreDNS, the database subnets on 5432, HTTPS to AWS APIs, and the pod identity
  agent 169.254.170.23:80, which pods need to obtain their credentials).
- **Environment and logging.** Every pod and the migrate job get `ENVIRONMENT` (= `envType`) and `LOG_LEVEL` (= `app.logLevel`, `INFO` in dev and prod). DEBUG only as an explicit, temporary override (`--set-string app.logLevel=DEBUG`); the application keeps `botocore`, `boto3`, `urllib3`, `s3transfer` and `psycopg` at WARNING even then.
- **Database trust file.** `app.sslRootCert` (`/app/db-trust-bundle.pem`) holds the RDS global bundle plus the Amazon Root CA 1 to 4: RDS Proxy presents an ACM certificate, which does not chain to the RDS CAs.
