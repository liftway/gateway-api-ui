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
Fail the render for unsafe or inconsistent combinations.
*/}}
{{- define "gateway-api-ui.validate" -}}
{{- if not (has (.Values.auth.mode | default "headers") (list "headers" "jwt")) -}}
{{- fail (printf "auth.mode must be 'headers' or 'jwt', got %q" (toString .Values.auth.mode)) -}}
{{- end -}}
{{- $days := toString .Values.config.certExpiryWarnDays -}}
{{- if or (not (regexMatch "^[0-9]+$" $days)) (lt (int $days) 1) (gt (int $days) 3650) -}}
{{- fail (printf "config.certExpiryWarnDays must be a whole number of days from 1 to 3650, got %q" $days) -}}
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
{{- end }}
