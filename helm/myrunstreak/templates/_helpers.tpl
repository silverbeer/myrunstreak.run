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
Chat app secrets as env vars; empty while the apps are off (SB-385, SB-2339).
*/}}
{{- define "myrunstreak.chatEnv" -}}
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
{{- if .Values.slack.enabled }}
- name: SLACK_BOT_TOKEN
  valueFrom:
    secretKeyRef:
      name: {{ .Values.slack.secretName }}
      key: bot-token
- name: SLACK_SIGNING_SECRET
  valueFrom:
    secretKeyRef:
      name: {{ .Values.slack.secretName }}
      key: signing-secret
{{- end }}
{{- end }}
