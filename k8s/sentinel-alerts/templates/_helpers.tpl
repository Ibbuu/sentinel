{{- define "sentinel-alerts.labels" -}}
severity: {{ .Values.severity | quote }}
sentinel_namespace: {{ .Values.targetNamespace | quote }}
sentinel_scrape_job: {{ .Values.job | quote }}
{{- end -}}
