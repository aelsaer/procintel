# packages/observability

`logs.py`: the shared log setup. One JSON line per record with time, level,
service, logger, message, request ID and tenant; secrets hidden; repeated
loop failures throttled. Operator alerts live in
`services/alerts/ops_alerts.py`. How to read the logs and turn on alert
e-mails: [docs/runbooks/logging-and-alerts.md](../../docs/runbooks/logging-and-alerts.md).

Metrics are served by the API at `/metrics`; the production Prometheus rules
are in `infra/monitoring/alerts.yml`.
