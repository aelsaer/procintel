# Logs and operator alerts

## Where the logs are

Every ProcIntel container writes its log to standard output. Docker keeps it.

```bash
docker logs --since 2h docker-api-1
docker logs --since 24h docker-ingestion-scheduler-1
docker logs -f docker-job-worker-1          # follow
```

Docker keeps at most 5 × 20 MB per container and deletes the oldest part
beyond that (`DOCKER_LOG_MAX_FILES`, `DOCKER_LOG_MAX_SIZE`). The setting
applies only when a container is created. Containers created before it keep
growing until they are recreated. Recreating a container deletes its log
history, so copy out what you need first.

## What a line looks like

The API, scheduler, worker and maintenance service write one JSON object per
line ([packages/observability/logs.py](../../packages/observability/logs.py)):

```json
{"time": "2026-12-28T13:29:40.968Z", "level": "INFO", "service": "api",
 "logger": "procintel.api.requests", "message": "POST /v1/workspace/login -> 201 in 48 ms",
 "request_id": "manual-check-1", "tenant_id": "00000000-…-000000000101",
 "event": "request", "method": "POST", "path": "/v1/workspace/login",
 "status": 201, "duration_ms": 48.2}
```

Times are in UTC. Set `PROCINTEL_LOG_FORMAT=text` for readable lines in a
terminal, and `PROCINTEL_LOG_LEVEL=DEBUG` for more detail. Database
passwords, bearer tokens, API keys and `password=`-style values are replaced
with `<hidden>` before a line is written, in messages, fields and tracebacks
alike.

Useful filters (with `jq`):

```bash
docker logs docker-api-1 2>&1 | grep '^{' | jq -c 'select(.level=="ERROR")'
docker logs docker-api-1 2>&1 | grep '^{' | jq -c 'select(.request_id=="<id from the X-Request-ID header>")'
docker logs docker-ingestion-scheduler-1 2>&1 | grep '^{' | jq -r 'select(.event=="step_finished" or .event=="step_failed") | "\(.time) \(.message)"'
```

## Events

| event | where | meaning |
|---|---|---|
| `request` | API | one line per request (health checks and `/metrics` are not logged); ERROR for 5xx, WARNING when slower than `PROCINTEL_SLOW_REQUEST_SECONDS` (10) |
| `request_failed` | API | an unhandled error, with its traceback; the caller gets a 500 carrying the same `request_id` |
| `audit_write_failed` | API | the request's audit row could not be stored; the response stood |
| `database_unavailable` / `database_ready` | API | the readiness check lost / regained the database (logged once per change) |
| `cycle_started`, `cycle_finished` | scheduler | the nightly cycle; `failed_steps` lists what failed |
| `step_started`, `step_finished`, `step_failed`, `step_skipped` | scheduler | each step of the cycle and each source download, with `duration_s` |
| `step_progress` | scheduler | a long step still running (every `PROCINTEL_PROGRESS_LOG_SECONDS`, 300) |
| `cycle_crashed` | scheduler | the cycle could not run at all (often: database down) |
| `window_stopped` | scheduler | a source download stopped early: `stopped_on` (the day that failed), `kept_to` (the last day kept), `upstream` (true: the source refused, its other jobs wait for the next night) |
| `interrupted_runs_closed` | scheduler | scheduled runs left `RUNNING` by a stopped program were closed as `FAILED` |
| `cycle_overrun` | scheduler | the nightly cycle is still running after 6 hours; `running_steps` names where |
| `loop_failed` / `loop_recovered` | worker, maintenance | a polling loop failing; first failure with traceback, then one line per 10 minutes |
| `ops_alert` | scheduler, maintenance | an operator alert (below) |
| `version_recorded` / `version_not_recorded` | API, worker, scheduler, maintenance | the commit the service started with, stored in `service_versions` (or why it could not be, retried each cycle) |

Every API response carries an `X-Request-ID` header. Quote it when reporting
a problem: it finds the request line and any error for that request.

## Operator alerts

[services/alerts/ops_alerts.py](../../services/alerts/ops_alerts.py) raises an
alert when:

- a nightly step or source download failed (one message per night, listing
  each failure);
- the nightly update could not run at all;
- the nightly update is still running after 6 hours (once, naming the step;
  it is not stopped). Late steps that wait on outside services stop at their
  own time limit and are listed as failed steps;
- the maintenance service could not reach the database for
  `PROCINTEL_DB_DOWN_ALERT_AFTER_CYCLES` cycles in a row (3 × 5 minutes);
  the all-clear follows when it can.
- the services run different code on two maintenance checks in a row
  (10 minutes): the API and the web answer with their commit on `/health`,
  the worker, the scheduler and the maintenance service from
  `service_versions`. The all-clear follows when they agree. Deploy with
  `infra/server/deploy.sh` ([move-to-server.md](move-to-server.md)).

Alerts are always written to the log (`event=ops_alert`). To also receive
them by e-mail, set these in `infra/docker/.env` and recreate the scheduler,
worker and maintenance containers:

```bash
PROCINTEL_OPS_ALERT_EMAIL=ops@example.com        # comma-separated
SMTP_HOST=smtp.example.com
SMTP_PORT=587
SMTP_USERNAME=...
SMTP_PASSWORD=...
SMTP_FROM_ADDRESS=procintel-alerts@example.com
```

The same alert is e-mailed at most once per
`PROCINTEL_OPS_ALERT_COOLDOWN_SECONDS` (6 hours); a database outage that
ends resets this, so the next outage is reported at once.

Nothing on this machine can send an alert when Docker Desktop itself is
down. Production also runs Prometheus with the rules in
[infra/monitoring/alerts.yml](../../infra/monitoring/alerts.yml).
