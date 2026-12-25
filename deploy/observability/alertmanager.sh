#!/bin/sh
# Alertmanager does not read the environment, so its configuration is written from it at the start.
set -eu
umask 077
cat > /tmp/alertmanager.yml <<END
global:
  smtp_smarthost: '$ALERT_SMTP'
  smtp_from: '$ALERT_FROM'
  smtp_auth_username: '${ALERT_SMTP_USER:-}'
  smtp_auth_password: '${ALERT_SMTP_PASSWORD:-}'
  smtp_require_tls: ${ALERT_SMTP_TLS:-true}
route:
  receiver: mail
  # One letter for what goes wrong together.
  group_by: [severity]
  group_wait: 15s
  group_interval: 2m
  repeat_interval: 4h
receivers:
  - name: mail
    email_configs:
      - to: '$ALERT_TO'
        send_resolved: true
        headers:
          subject: '{{ if eq .Status "firing" }}{{ range .Alerts.Firing }}{{ .Labels.alertname }} {{ end }}{{ else }}Over: {{ range .Alerts.Resolved }}{{ .Labels.alertname }} {{ end }}{{ end }}'
        html: ''
        text: |
          {{ range .Alerts }}{{ if eq .Status "resolved" }}Over: {{ end }}{{ .Annotations.summary }}
          First: {{ .Annotations.first_step }}
          Since: {{ .StartsAt.UTC.Format "2006-01-02 15:04:05" }} UTC

          {{ end }}
# While a process is down, what follows from it need not be said as well.
inhibit_rules:
  - source_matchers: [alertname = ProcessDown, process =~ "worker|scheduler"]
    target_matchers: [alertname =~ "HoldsDoNotEnd|WorkOverdue"]
END
exec alertmanager --config.file=/tmp/alertmanager.yml --storage.path=/alertmanager \
    --cluster.listen-address=
