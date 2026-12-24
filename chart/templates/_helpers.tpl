{{/* Namespace guard: the release namespace is the namespace of every object. */}}
{{- define "calc.namespace" -}}
{{- if ne .Release.Namespace .Values.namespace.name -}}
{{- fail (printf "release namespace %q must be %q (use --namespace %s)" .Release.Namespace .Values.namespace.name .Values.namespace.name) -}}
{{- end -}}
{{- .Release.Namespace -}}
{{- end -}}

{{/* Labels. Call with a dict: root, name, component. */}}
{{- define "calc.labels" -}}
app.kubernetes.io/name: {{ .name }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
app.kubernetes.io/part-of: calculator
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .root.Chart.Name .root.Chart.Version | replace "+" "_" }}
{{- end -}}

{{- define "calc.selectorLabels" -}}
app.kubernetes.io/name: {{ .name }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
{{- end -}}

{{/* Image by digest only. */}}
{{- define "calc.image" -}}
{{- $repository := required "image.repository is required (set by the deployment)" .Values.image.repository -}}
{{- $digest := required "image.digest is required (set by the deployment)" .Values.image.digest -}}
{{- if not (regexMatch "^sha256:[0-9a-f]{64}$" $digest) -}}
{{- fail (printf "image.digest must look like sha256:<64 hex>, got %q" $digest) -}}
{{- end -}}
{{- if regexMatch "@|:[^/]*$" $repository -}}
{{- fail "image.repository must not contain a tag or a digest" -}}
{{- end -}}
{{- printf "%s@%s" $repository $digest -}}
{{- end -}}

{{/*
Parts that depend on the cloud are named calc.<cloud>.<part>: dataStore, podEnv, accountAnnotations and egressRules (networkpolicy.yaml).
The ones of AWS are in this chart; a chart that wraps this one for another cloud defines its own.
*/}}
{{- define "calc.dataStore" -}}
{{- include (printf "calc.%s.dataStore" .Values.cloud) . -}}
{{- end -}}

{{/* Data store of the release; any other value stops the render. */}}
{{- define "calc.aws.dataStore" -}}
{{- $store := .Values.app.dataStore -}}
{{- if not (has $store (list "postgres" "dynamodb")) -}}
{{- fail (printf "app.dataStore must be postgres or dynamodb, got %q" (toString $store)) -}}
{{- end -}}
{{- if and (eq $store "dynamodb") (eq .Values.envType "prod") -}}
{{- fail "app.dataStore=dynamodb is for dev only" -}}
{{- end -}}
{{- $store -}}
{{- end -}}

{{/* Environment shared by every pod (HTTP, worker, migrate job), ENVIRONMENT included: plain values, none is a secret. */}}
{{- define "calc.envCommon" -}}
- name: AWS_REGION
  value: {{ .Values.region | quote }}
- name: ENVIRONMENT
  value: {{ required "envType is required (dev or prod)" .Values.envType | quote }}
- name: ALERTS_TOPIC_ARN
  value: {{ required "app.alertsTopicArn is required" .Values.app.alertsTopicArn | quote }}
{{- if eq (include "calc.dataStore" .) "dynamodb" }}
- name: DATA_STORE
  value: "dynamodb"
- name: HISTORY_TABLE_NAME
  value: {{ required "app.historyTableName is required with app.dataStore=dynamodb" .Values.app.historyTableName | quote }}
{{- else }}
- name: APP_SECRET_ARN
  value: {{ required "app.appSecretArn is required" .Values.app.appSecretArn | quote }}
- name: DB_HOST
  value: {{ required "app.dbHost is required" .Values.app.dbHost | quote }}
- name: DB_PORT
  value: {{ .Values.app.dbPort | toString | quote }}
- name: DB_NAME
  value: {{ .Values.app.dbName | quote }}
{{- end }}
- name: LOG_LEVEL
  value: {{ .Values.app.logLevel | quote }}
{{- if eq (include "calc.dataStore" .) "postgres" }}
- name: SSL_ROOT_CERT
  value: {{ .Values.app.sslRootCert | quote }}
{{- end }}
{{- end -}}

{{/* HTTP pods and the migration job also get the CORS origin. */}}
{{- define "calc.env" -}}
{{ include "calc.envCommon" . }}
- name: ALLOWED_ORIGIN
  value: {{ required "app.allowedOrigin is required" .Values.app.allowedOrigin | quote }}
{{- end -}}

{{/* The ingestion worker: common settings plus the queue and the bucket. */}}
{{- define "calc.workerEnv" -}}
{{ include "calc.envCommon" . }}
- name: INGEST_QUEUE_URL
  value: {{ required "ingest.queueUrl is required for the ingest worker" .Values.ingest.queueUrl | quote }}
- name: INGEST_BUCKET
  value: {{ required "ingest.bucketName is required for the ingest worker" .Values.ingest.bucketName | quote }}
{{- end -}}

{{/* Variables of a pod. Call with a dict: root, name, serviceAccount. */}}
{{- define "calc.aws.podEnv" -}}
{{- $v := .root.Values -}}
{{- if eq .name "ingest" -}}
{{ include "calc.workerEnv" .root }}
{{- else -}}
{{ include "calc.env" .root }}
{{- end }}
{{- if eq .name "history" }}
- name: CURSOR_KEY_SECRET_ARN
  value: {{ required "cursor.secretArn is required for the history workload" $v.cursor.secretArn | quote }}
{{- else if eq .name "migrate" }}
- name: MASTER_SECRET_ARN
  value: {{ required "app.masterSecretArn is required for the migrate job" $v.app.masterSecretArn | quote }}
- name: MIGRATE_DEADLINE_SECONDS
  value: {{ $v.migrate.activeDeadlineSeconds | quote }}
- name: DB_INSTANCE_HOST
  value: {{ required "app.dbInstanceHost is required for the migrate job" $v.app.dbInstanceHost | quote }}
{{- end }}
{{- end -}}

{{/* Names of the service accounts, as a JSON list: the value is a list, or a map from name to settings. */}}
{{- define "calc.accountNames" -}}
{{- if kindIs "map" .Values.serviceAccounts -}}
{{- keys .Values.serviceAccounts | sortAlpha | toJson -}}
{{- else -}}
{{- .Values.serviceAccounts | toJson -}}
{{- end -}}
{{- end -}}

{{/* Pod Identity associations need no annotation. Call with a dict: root, name. */}}
{{- define "calc.aws.accountAnnotations" -}}{{- end -}}

{{- define "calc.podSecurityContext" -}}
runAsNonRoot: true
runAsUser: {{ .Values.securityContext.runAsUser }}
runAsGroup: {{ .Values.securityContext.runAsGroup }}
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{- define "calc.containerSecurityContext" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
runAsNonRoot: true
privileged: false
capabilities:
  drop:
    - ALL
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{/* Resources of a profile (requests and limits are mandatory). Call with a dict: root, profile. */}}
{{- define "calc.resources" -}}
{{- $p := index .root.Values.resourceProfiles .profile | default dict -}}
{{- if not (and $p.requests $p.limits) -}}
{{- fail (printf "resource profile %q needs requests and limits" .profile) -}}
{{- end -}}
requests:
  cpu: {{ $p.requests.cpu | quote }}
  memory: {{ $p.requests.memory | quote }}
limits:
  cpu: {{ $p.limits.cpu | quote }}
  memory: {{ $p.limits.memory | quote }}
{{- end -}}

{{/*
Annotations of the load balancer that the ingress guard allows. Scheme, TLS policy, load balancer attributes and tags
come from the IngressClassParams of the platform class, not from the objects. The listener-level ones are
"Exclusive" in an IngressGroup (same value on every Ingress of the group), so both Ingress objects get the same text
from here.
*/}}
{{- define "calc.albAnnotations" -}}
{{- $v := .Values -}}
{{- if and $v.ingress.wafRequired (not $v.ingress.wafAclArn) -}}
{{- fail "ingress.wafAclArn is required in this environment" -}}
{{- end -}}
alb.ingress.kubernetes.io/target-type: ip
alb.ingress.kubernetes.io/backend-protocol: HTTPS
alb.ingress.kubernetes.io/healthcheck-protocol: HTTPS
alb.ingress.kubernetes.io/healthcheck-path: {{ $v.probes.path | quote }}
alb.ingress.kubernetes.io/listen-ports: '[{"HTTP":80},{"HTTPS":443}]'
alb.ingress.kubernetes.io/ssl-redirect: "443"
alb.ingress.kubernetes.io/certificate-arn: {{ required "ingress.certificateArn is required" $v.ingress.certificateArn | quote }}
{{- /* Frontend group (equal to the platform value) then the backend group of the platform: the order the ingress guard accepts */}}
alb.ingress.kubernetes.io/security-groups: {{ printf "%s,%s" (required "ingress.securityGroupId is required" $v.ingress.securityGroupId) (required "ingress.backendSecurityGroupId is required" $v.ingress.backendSecurityGroupId) | quote }}
alb.ingress.kubernetes.io/manage-backend-security-group-rules: "false"
{{- if $v.ingress.wafAclArn }}
alb.ingress.kubernetes.io/wafv2-acl-arn: {{ $v.ingress.wafAclArn | quote }}
{{- end }}
{{- end -}}
