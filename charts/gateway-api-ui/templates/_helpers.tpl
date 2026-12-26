{{/*
Expand the name of the chart.
*/}}
{{- define "gateway-api-ui.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
We truncate at 63 chars because some Kubernetes name fields are limited to this (by the DNS naming spec).
If release name contains chart name it will be used as a full name.
*/}}
{{- define "gateway-api-ui.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Create chart name and version as used by the chart label.
*/}}
{{- define "gateway-api-ui.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels
*/}}
{{- define "gateway-api-ui.labels" -}}
helm.sh/chart: {{ include "gateway-api-ui.chart" . }}
{{ include "gateway-api-ui.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels
*/}}
{{- define "gateway-api-ui.selectorLabels" -}}
app.kubernetes.io/name: {{ include "gateway-api-ui.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Container image reference: repository@digest when image.digest is set, else repository:tag.
*/}}
{{- define "gateway-api-ui.image" -}}
{{- if .Values.image.digest -}}
{{- printf "%s@%s" .Values.image.repository .Values.image.digest -}}
{{- else -}}
{{- printf "%s:%s" .Values.image.repository (.Values.image.tag | default .Chart.AppVersion) -}}
{{- end -}}
{{- end }}

{{/*
Create the name of the service account to use
*/}}
{{- define "gateway-api-ui.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "gateway-api-ui.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{/*
True (non-empty) when the NetworkPolicy must be rendered.
- networkPolicy.enabled=true            -> yes
- networkPolicy.enabled unset (null)    -> yes in header mode, no otherwise
- networkPolicy.enabled=false           -> no, except in header mode without
                                           networkPolicy.acknowledgeHeaderModeRisk
*/}}
{{- define "gateway-api-ui.networkPolicyEnabled" -}}
{{- $np := .Values.networkPolicy -}}
{{- $headerMode := and .Values.auth.enabled (eq (.Values.auth.mode | default "headers") "headers") -}}
{{- if kindIs "bool" $np.enabled -}}
  {{- if $np.enabled -}}true{{- else if and $headerMode (not $np.acknowledgeHeaderModeRisk) -}}true{{- end -}}
{{- else if $headerMode -}}true{{- end -}}
{{- end }}

{{/*
True (non-empty) when the app is in header mode.
*/}}
{{- define "gateway-api-ui.headerMode" -}}
{{- if and .Values.auth.enabled (eq (.Values.auth.mode | default "headers") "headers") -}}true{{- end -}}
{{- end }}

{{/*
True (non-empty) when the NetworkPolicy lets every pod of the release namespace in:
networkPolicy.allowSameNamespace, unless networkPolicy.strict switches it off in header mode.
*/}}
{{- define "gateway-api-ui.sameNamespaceTrust" -}}
{{- if and .Values.networkPolicy.allowSameNamespace (not (and .Values.networkPolicy.strict (include "gateway-api-ui.headerMode" .))) -}}true{{- end -}}
{{- end }}

{{/*
Fail the render for unsafe or inconsistent combinations.
*/}}
{{- define "gateway-api-ui.validate" -}}
{{- if not (has (.Values.auth.mode | default "headers") (list "headers" "jwt")) -}}
{{- fail (printf "auth.mode must be 'headers' or 'jwt', got %q" (toString .Values.auth.mode)) -}}
{{- end -}}
{{- $vis := .Values.auth.visibility | default "all" -}}
{{- if not (has $vis (list "all" "access-review" "static")) -}}
{{- fail (printf "auth.visibility must be 'all', 'access-review' or 'static', got %q" (toString $vis)) -}}
{{- end -}}
{{- if and (ne $vis "all") (or (not .Values.auth.enabled) (ne (.Values.auth.mode | default "headers") "jwt")) -}}
{{- fail (printf "auth.visibility=%s requires auth.enabled=true and auth.mode=jwt: per-user visibility needs a verified user and group list from a signed token" (toString $vis)) -}}
{{- end -}}
{{- $days := toString .Values.config.certExpiryWarnDays -}}
{{- if or (not (regexMatch "^[0-9]+$" $days)) (lt (int $days) 1) (gt (int $days) 3650) -}}
{{- fail (printf "config.certExpiryWarnDays must be a whole number of days from 1 to 3650, got %q" $days) -}}
{{- end -}}
{{- if not (has (.Values.config.cacheMode | default "watch") (list "watch" "ttl")) -}}
{{- fail (printf "config.cacheMode must be 'watch' or 'ttl', got %q" (toString .Values.config.cacheMode)) -}}
{{- end -}}
{{- if and .Values.write.enabled (not .Values.auth.enabled) (not .Values.write.allowUnauthenticated) -}}
{{- fail "write.enabled=true requires auth.enabled=true. Without authentication anyone who can reach the Service could modify Gateway API objects. Set write.allowUnauthenticated=true only for a throw-away cluster." -}}
{{- end -}}
{{- if and .Values.auth.enabled (eq .Values.auth.mode "jwt") -}}
{{- if not .Values.auth.jwt.jwksUrl -}}
{{- fail "auth.mode=jwt requires auth.jwt.jwksUrl" -}}
{{- end -}}
{{- if not (hasPrefix "https://" .Values.auth.jwt.jwksUrl) -}}
{{- fail "auth.jwt.jwksUrl must be an https:// URL" -}}
{{- end -}}
{{- if not .Values.auth.jwt.issuer -}}
{{- fail "auth.mode=jwt requires auth.jwt.issuer" -}}
{{- end -}}
{{- end -}}
{{- if and .Values.networkPolicy.strict (include "gateway-api-ui.headerMode" .) -}}
{{- if not .Values.networkPolicy.from -}}
{{- fail "networkPolicy.strict=true with auth.mode=headers requires networkPolicy.from to name the proxy (for example the namespace of your gateway's proxy pods); same-namespace trust is off, so without it nothing could reach the dashboard" -}}
{{- end -}}
{{- if and (kindIs "bool" .Values.networkPolicy.enabled) (not .Values.networkPolicy.enabled) -}}
{{- fail "networkPolicy.strict=true with auth.mode=headers cannot be combined with networkPolicy.enabled=false" -}}
{{- end -}}
{{- end -}}
{{- if and (include "gateway-api-ui.networkPolicyEnabled" .) (not (include "gateway-api-ui.sameNamespaceTrust" .)) (not .Values.networkPolicy.from) -}}
{{- fail "networkPolicy: allowSameNamespace=false with empty networkPolicy.from leaves the policy's only ingress rule without any 'from', and in the NetworkPolicy API that admits every source instead of none; name the pods that may reach the dashboard in networkPolicy.from or set allowSameNamespace=true" -}}
{{- end -}}
{{- if .Values.metrics.separatePort -}}
{{- $p := int .Values.metrics.port -}}
{{- if or (lt $p 1) (gt $p 65535) (eq $p 8000) (eq $p (int .Values.service.port)) -}}
{{- fail (printf "metrics.port must be a port number from 1 to 65535, not 8000 and not service.port, got %v" $p) -}}
{{- end -}}
{{- end -}}
{{- if and .Values.image.digest (not (regexMatch "^sha256:[a-f0-9]{64}$" .Values.image.digest)) -}}
{{- fail (printf "image.digest must look like sha256:<64 lowercase hex characters>, got %q" (toString .Values.image.digest)) -}}
{{- end -}}
{{- if and .Values.podDisruptionBudget.enabled (kindIs "invalid" .Values.podDisruptionBudget.minAvailable) (kindIs "invalid" .Values.podDisruptionBudget.maxUnavailable) -}}
{{- fail "podDisruptionBudget.enabled=true requires podDisruptionBudget.minAvailable or podDisruptionBudget.maxUnavailable" -}}
{{- end -}}
{{- end }}
