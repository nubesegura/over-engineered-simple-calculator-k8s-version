{{/* Google parts of the shared chart (see chart/templates/_helpers.tpl). They receive the values of that chart. */}}
{{- define "calc.gcp.dataStore" -}}
{{- $store := .Values.app.dataStore -}}
{{- if not (has $store (list "firestore" "postgres")) -}}
{{- fail (printf "app.dataStore must be firestore or postgres, got %q" (toString $store)) -}}
{{- end -}}
{{- $store -}}
{{- end -}}

{{/* Google account of a workload. Call with a dict: root, name. */}}
{{- define "calc.gcp.accountEmail" -}}
{{- $account := index .root.Values.serviceAccounts .name | default dict -}}
{{- required (printf "serviceAccounts.%s.email is required" .name) $account.email -}}
{{- end -}}

{{- define "calc.gcp.accountAnnotations" -}}
iam.gke.io/gcp-service-account: {{ include "calc.gcp.accountEmail" . | quote }}
{{- end -}}

{{/* Cloud SQL signs in a service account by its address without the last part. */}}
{{- define "calc.gcp.databaseUser" -}}
{{- include "calc.gcp.accountEmail" . | trimSuffix ".gserviceaccount.com" -}}
{{- end -}}

{{/* Variables of a pod. Call with a dict: root, name, serviceAccount. */}}
{{- define "calc.gcp.podEnv" -}}
{{- $root := .root -}}
{{- $v := .root.Values -}}
- name: CLOUD_PROVIDER
  value: "gcp"
- name: GCP_PROJECT_ID
  value: {{ required "app.projectId is required" $v.app.projectId | quote }}
- name: ENVIRONMENT
  value: {{ required "envType is required (dev or prod)" $v.envType | quote }}
- name: LOG_LEVEL
  value: {{ $v.app.logLevel | quote }}
- name: DATA_STORE
  value: {{ include "calc.dataStore" $root | quote }}
{{- if eq (include "calc.dataStore" $root) "firestore" }}
- name: FIRESTORE_DATABASE
  value: {{ required "app.firestoreDatabase is required with app.dataStore=firestore" $v.app.firestoreDatabase | quote }}
{{- else }}
- name: DB_HOST
  value: {{ required "app.dbHost is required" $v.app.dbHost | quote }}
- name: DB_PORT
  value: {{ $v.app.dbPort | toString | quote }}
- name: DB_NAME
  value: {{ $v.app.dbName | quote }}
- name: DB_USER
  value: {{ include "calc.gcp.databaseUser" (dict "root" $root "name" .serviceAccount) | quote }}
- name: SSL_ROOT_CERT
  value: {{ $v.app.sslRootCert | quote }}
{{- end }}
{{- if eq .name "ingest" }}
- name: INGEST_SUBSCRIPTION
  value: {{ required "ingest.subscription is required for the ingest worker" $v.ingest.subscription | quote }}
- name: INGEST_BUCKET
  value: {{ required "ingest.bucketName is required for the ingest worker" $v.ingest.bucketName | quote }}
{{- else if eq .name "migrate" }}
{{- range $account := list "calc" "history" "ingest" }}
- name: {{ printf "DB_USER_%s" (upper $account) }}
  value: {{ include "calc.gcp.databaseUser" (dict "root" $root "name" $account) | quote }}
{{- end }}
{{- else }}
- name: ALLOWED_ORIGIN
  value: {{ required "app.allowedOrigin is required" $v.app.allowedOrigin | quote }}
- name: COGNITO_ISSUER
  value: {{ printf "https://cognito-idp.%s.amazonaws.com/%s" $v.region (required "auth.userPoolId is required" $v.auth.userPoolId) | quote }}
- name: COGNITO_CLIENT_ID
  value: {{ required "auth.appClientId is required" $v.auth.appClientId | quote }}
{{- if eq .name "history" }}
- name: CURSOR_KEY_SECRET_ID
  value: {{ required "cursor.secretId is required for the history workload" $v.cursor.secretId | quote }}
{{- end }}
{{- end }}
{{- end -}}
