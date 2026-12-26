{{- define "lotse.name" -}}
{{- .Release.Name | trunc 40 | trimSuffix "-" -}}
{{- end -}}

{{/* Labels for an object: call with (dict "ctx" . "component" "api"). */}}
{{- define "lotse.labels" -}}
app.kubernetes.io/name: lotse
app.kubernetes.io/instance: {{ .ctx.Release.Name }}
app.kubernetes.io/component: {{ .component }}
app.kubernetes.io/managed-by: {{ .ctx.Release.Service }}
helm.sh/chart: {{ .ctx.Chart.Name }}-{{ .ctx.Chart.Version }}
{{- end -}}

{{- define "lotse.selector" -}}
app.kubernetes.io/name: lotse
app.kubernetes.io/instance: {{ .ctx.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{- define "lotse.secretName" -}}
{{- required "secrets.existingSecret is required" .Values.secrets.existingSecret -}}
{{- end -}}

{{- define "lotse.image" -}}
{{- required "image.repository is required" .Values.image.repository -}}:{{- required "image.tag is required" .Values.image.tag -}}
{{- end -}}

{{/* The console image; its tag defaults to the API's, since both are built from one commit. */}}
{{- define "lotse.consoleImage" -}}
{{- required "console.image.repository is required" .Values.console.image.repository -}}:{{- .Values.console.image.tag | default .Values.image.tag | required "image.tag is required" -}}
{{- end -}}

{{/* Origin of the presigned upload URLs: the endpoint for an S3-compatible server (path-style
     addresses), otherwise the bucket's virtual-hosted AWS address. */}}
{{- define "lotse.objectStoreOrigin" -}}
{{- $origin := "" -}}
{{- with .Values.objectStore.endpointUrl -}}
{{- $u := urlParse . -}}
{{- $origin = printf "%s://%s" $u.scheme $u.host -}}
{{- else -}}
{{- $origin = printf "https://%s.s3.%s.amazonaws.com" (required "objectStore.bucket is required" .Values.objectStore.bucket) .Values.objectStore.region -}}
{{- end -}}
{{- if not (regexMatch "^https?://[a-z0-9.-]+(:[0-9]{1,5})?$" $origin) -}}
{{- fail (printf "objectStore: %q is not an origin the console's CSP can name" $origin) -}}
{{- end -}}
{{- $origin -}}
{{- end -}}

{{- define "lotse.publicUrl" -}}
{{- if .Values.ingress.tls.enabled -}}https{{- else -}}http{{- end -}}://{{- required "host is required" .Values.host -}}
{{- end -}}

{{- define "lotse.dbHost" -}}
{{- if .Values.postgres.enabled -}}
{{- include "lotse.name" . -}}-postgres
{{- else -}}
{{- required "postgres.host is required when postgres.enabled is false" .Values.postgres.host -}}
{{- end -}}
{{- end -}}

{{/* One env entry read from the Secret: (dict "ctx" . "key" "POSTGRES_PASSWORD"). */}}
{{- define "lotse.secretEnv" -}}
- name: {{ .name | default .key }}
  valueFrom:
    secretKeyRef:
      name: {{ include "lotse.secretName" .ctx }}
      key: {{ .key }}
{{- end -}}

{{/* Hardened container security context shared by every workload. */}}
{{- define "lotse.containerSecurity" -}}
allowPrivilegeEscalation: false
capabilities:
  drop: ["ALL"]
{{- end -}}


{{/* Database URLs for the runtime roles (API and worker): call with the root context. */}}
{{- define "lotse.appDbEnv" -}}
{{- $db := include "lotse.dbHost" . -}}
{{ include "lotse.secretEnv" (dict "ctx" . "key" "LOTSE_APP_DB_PASSWORD") }}
{{ include "lotse.secretEnv" (dict "ctx" . "key" "LOTSE_PLATFORM_DB_PASSWORD") }}
# $(VAR) is expanded by Kubernetes from the entries above.
- name: LOTSE_DATABASE_URL
  value: postgresql+asyncpg://lotse_app:$(LOTSE_APP_DB_PASSWORD)@{{ $db }}:5432/lotse
- name: LOTSE_PLATFORM_DATABASE_URL
  value: postgresql://lotse_platform:$(LOTSE_PLATFORM_DB_PASSWORD)@{{ $db }}:5432/lotse
{{- end -}}

{{/* The in-cluster Ollama's OpenAI-compatible base URL. */}}
{{- define "lotse.ollamaUrl" -}}
http://{{ include "lotse.name" . }}-ollama:11434/v1
{{- end -}}

{{/* Chat providers: the values, else the in-cluster Ollama as "ollama", else none (empty). */}}
{{- define "lotse.providerValues" -}}
{{- if .Values.llm.providers -}}
{{- toJson .Values.llm.providers -}}
{{- else if .Values.ollama.enabled -}}
{{- toJson (dict "ollama" (dict "baseUrl" (include "lotse.ollamaUrl" .))) -}}
{{- end -}}
{{- end -}}

{{/* LOTSE_LLM_PROVIDERS without keys. Names must survive case-folded variable names. */}}
{{- define "lotse.llmProviders" -}}
{{- $out := dict -}}
{{- range $name, $provider := (include "lotse.providerValues" . | fromJson) -}}
{{- if not (regexMatch "^[a-z][a-z0-9]*$" $name) -}}
{{- fail (printf "llm.providers: name %q must be lower-case letters and digits" $name) -}}
{{- end -}}
{{- $entry := dict "base_url" (required (printf "llm.providers.%s.baseUrl is required" $name) $provider.baseUrl) -}}
{{- with $provider.timeoutSeconds -}}
{{- $_ := set $entry "timeout_seconds" . -}}
{{- end -}}
{{- $_ := set $out $name $entry -}}
{{- end -}}
{{- toJson $out -}}
{{- end -}}

{{/* Chat provider keys from the Secret, merged by settings into their provider (API only). */}}
{{- define "lotse.llmKeyEnv" -}}
{{- range $name, $provider := .Values.llm.providers }}
{{- if $provider.apiKey }}
{{ include "lotse.secretEnv" (dict "ctx" $ "key" (printf "LOTSE_LLM_%s_API_KEY" (upper $name)) "name" (printf "LOTSE_LLM_PROVIDERS__%s__API_KEY" $name)) }}
{{- end }}
{{- end }}
{{- end -}}

{{/* The embeddings key from the Secret, when the endpoint needs one (API and worker). */}}
{{- define "lotse.embedKeyEnv" -}}
{{- if .Values.embeddings.apiKey }}
{{ include "lotse.secretEnv" (dict "ctx" . "key" "LOTSE_EMBED_API_KEY") }}
{{- end }}
{{- end -}}
