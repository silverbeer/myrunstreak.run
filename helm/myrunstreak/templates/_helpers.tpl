{{- define "myrunstreak.name" -}}
{{- .Chart.Name | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "myrunstreak.fullname" -}}
{{- printf "%s" .Release.Name | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "myrunstreak.labels" -}}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
app.kubernetes.io/name: {{ include "myrunstreak.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{- define "myrunstreak.selectorLabels" -}}
app.kubernetes.io/name: {{ include "myrunstreak.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Telegram secrets as env vars; empty while Telegram is off (SB-385).
*/}}
{{- define "myrunstreak.telegramEnv" -}}
{{- if .Values.telegram.enabled }}
- name: TELEGRAM_BOT_TOKEN
  valueFrom:
    secretKeyRef:
      name: {{ .Values.telegram.secretName }}
      key: bot-token
- name: TELEGRAM_WEBHOOK_SECRET
  valueFrom:
    secretKeyRef:
      name: {{ .Values.telegram.secretName }}
      key: webhook-secret
{{- end }}
{{- end }}
