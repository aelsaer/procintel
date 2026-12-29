"""Logging and operator alerts, end to end against a real database.

- the API writes one request line with the request ID, answers an unhandled
  error with a 500 that carries the ID, logs the traceback without secrets,
  and stores the request-level audit row that never reached the table
  before (the table definition lacked request_id and outcome);
- an audit row that can't be written is logged, not swallowed;
- the readiness check logs a database outage once and the recovery once;
- the nightly cycle runs its real database steps, reports a failed step,
  and e-mails the operator through a real (local) SMTP conversation;
- a cycle that can't start is alerted as "stopped";
- the maintenance service alerts after consecutive outages and sends the
  all-clear when the database is back.

Skipped unless $DATABASE_URL points at a disposable test database.
"""

from __future__ import annotations

import email
import email.policy
import io
import json
import logging
import os
import socketserver
import threading
import uuid

import httpx
import pytest
import respx
import sqlalchemy as sa
from httpx import ASGITransport
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api.auth import DEV_TENANT_ID
from packages.observability.logs import JsonFormatter, configure_logging

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL not set — see module docstring")

UNREACHABLE_DATABASE_URL = "postgresql://procintel:nopass@127.0.0.1:1/procintel_unreachable_test"


def _async_url(value: str) -> str:
    return value.replace("postgresql://", "postgresql+asyncpg://", 1)


class SmtpSink:
    """A tiny SMTP server on 127.0.0.1 that keeps what it receives."""

    def __init__(self) -> None:
        self.messages: list[tuple[list[str], email.message.EmailMessage]] = []
        sink = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                self.wfile.write(b"220 sink ESMTP\r\n")
                recipients: list[str] = []
                while True:
                    raw = self.rfile.readline()
                    if not raw:
                        return
                    command = raw.decode("utf-8", "replace").strip()
                    upper = command.upper()
                    if upper.startswith(("EHLO", "HELO")):
                        self.wfile.write(b"250 sink\r\n")
                    elif upper.startswith("MAIL FROM"):
                        recipients = []
                        self.wfile.write(b"250 OK\r\n")
                    elif upper.startswith("RCPT TO"):
                        recipients.append(command.split(":", 1)[1].strip().strip("<>"))
                        self.wfile.write(b"250 OK\r\n")
                    elif upper == "DATA":
                        self.wfile.write(b"354 end with .\r\n")
                        lines = []
                        while True:
                            line = self.rfile.readline()
                            if line in (b".\r\n", b".\n", b""):
                                break
                            lines.append(line[1:] if line.startswith(b"..") else line)
                        message = email.message_from_bytes(b"".join(lines), policy=email.policy.default)
                        sink.messages.append((recipients, message))
                        self.wfile.write(b"250 queued\r\n")
                    elif upper == "QUIT":
                        self.wfile.write(b"221 bye\r\n")
                        return
                    else:
                        self.wfile.write(b"250 OK\r\n")

        self._server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def subjects(self) -> list[str]:
        return [str(message["Subject"]) for _, message in self.messages]


@pytest.fixture
def smtp_sink(monkeypatch):
    from services.alerts import ops_alerts

    sink = SmtpSink()
    monkeypatch.setenv("PROCINTEL_OPS_ALERT_EMAIL", "ops@example.test")
    monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SMTP_PORT", str(sink.port))
    monkeypatch.setenv("SMTP_USE_TLS", "false")
    monkeypatch.delenv("SMTP_USERNAME", raising=False)
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)
    # A fresh alerter per test, so one test's cooldown can't hide another's mail.
    monkeypatch.setattr(ops_alerts, "_default", None)
    yield sink
    sink.close()


@pytest.fixture
def json_log():
    """The production handler, writing JSON lines to a buffer while the test runs."""
    buffer = io.StringIO()
    handler = configure_logging("api", fmt="json", level="INFO", stream=buffer)
    yield lambda: [json.loads(line) for line in buffer.getvalue().splitlines()]
    logging.getLogger().removeHandler(handler)


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("PROCINTEL_DEV_AUTH", "1")
    from apps.api.main import app

    return app


async def _audit_rows(request_id: str) -> list[sa.Row]:
    engine = create_async_engine(_async_url(DATABASE_URL))
    try:
        async with engine.connect() as conn:
            return (
                await conn.execute(
                    sa.text(
                        "SELECT action, outcome, request_id, host(ip_address) AS ip, details->>'status_code' AS status "
                        "FROM audit_log WHERE request_id = :request_id"
                    ),
                    {"request_id": request_id},
                )
            ).all()
    finally:
        await engine.dispose()


async def _delete_audit_rows(request_ids: list[str]) -> None:
    engine = create_async_engine(_async_url(DATABASE_URL))
    try:
        async with engine.begin() as conn:
            await conn.execute(
                sa.text("DELETE FROM audit_log WHERE request_id = ANY(:ids) OR (tenant_id = :tenant AND action = 'login')"),
                {"ids": request_ids, "tenant": uuid.UUID(DEV_TENANT_ID)},
            )
    finally:
        await engine.dispose()


async def test_request_line_carries_the_request_id_and_the_request_audit_row_is_stored(api, caplog):
    caplog.set_level(logging.INFO, logger="procintel.api.requests")
    request_id = f"itest-{uuid.uuid4()}"
    try:
        async with httpx.AsyncClient(transport=ASGITransport(app=api), base_url="http://test") as client:
            response = await client.post("/v1/workspace/login", headers={"X-Request-ID": request_id})
            await client.get("/health/ready")
        assert response.status_code == 201
        assert response.headers["X-Request-ID"] == request_id

        lines = [record for record in caplog.records if record.name == "procintel.api.requests"]
        assert len(lines) == 1, "health checks must not write request lines"
        line = lines[0]
        assert (line.method, line.path, line.status, line.request_id) == ("POST", "/v1/workspace/login", 201, request_id)
        assert line.tenant_id == DEV_TENANT_ID
        assert line.duration_ms >= 0

        rows = await _audit_rows(request_id)
        assert [(row.action, row.outcome, row.ip, row.status) for row in rows] == [
            ("http.post", "SUCCESS", "127.0.0.1", "201")
        ]
    finally:
        await _delete_audit_rows([request_id])


async def test_a_forged_request_id_is_replaced(api, caplog):
    caplog.set_level(logging.INFO, logger="procintel.api.requests")
    async with httpx.AsyncClient(transport=ASGITransport(app=api), base_url="http://test") as client:
        response = await client.get("/v1/processes?limit=1", headers={"X-Request-ID": "x\" injected=1 " + "a" * 200})
    issued = response.headers["X-Request-ID"]
    assert uuid.UUID(issued)
    line = next(record for record in caplog.records if getattr(record, "event", None) == "request")
    assert line.request_id == issued


async def test_unhandled_error_is_logged_with_its_request_and_answered_with_the_id(api, json_log):
    path = "/v1/__logging_test/boom"

    async def boom() -> dict:
        logging.getLogger("procintel.test").warning("inside the request")
        raise RuntimeError("could not reach postgresql://procintel:s3cret@postgres:5432/db")

    api.add_api_route(path, boom, methods=["GET"])
    try:
        async with httpx.AsyncClient(transport=ASGITransport(app=api), base_url="http://test") as client:
            response = await client.get(path, headers={"X-Request-ID": "itest-boom-1"})
    finally:
        api.router.routes[:] = [route for route in api.router.routes if getattr(route, "path", None) != path]

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error", "request_id": "itest-boom-1"}
    assert response.headers["X-Request-ID"] == "itest-boom-1"

    lines = json_log()
    inside = next(line for line in lines if line["message"] == "inside the request")
    assert inside["request_id"] == "itest-boom-1", "logs written inside the route carry the request ID"

    failure = next(line for line in lines if line.get("event") == "request_failed")
    assert failure["level"] == "ERROR" and failure["service"] == "api"
    assert (failure["method"], failure["path"], failure["request_id"]) == ("GET", path, "itest-boom-1")
    assert "RuntimeError" in failure["exception"]
    assert "s3cret" not in json.dumps(lines)

    request_line = next(line for line in lines if line.get("event") == "request")
    assert (request_line["status"], request_line["level"]) == (500, "ERROR")


async def test_an_audit_row_that_cannot_be_written_is_logged(api, json_log, monkeypatch):
    import apps.api.main as main

    broken = sa.Table("audit_log", sa.MetaData(), sa.Column("id", sa.Uuid))
    monkeypatch.setattr(main, "audit_log", broken)
    async with httpx.AsyncClient(transport=ASGITransport(app=api), base_url="http://test") as client:
        response = await client.post("/v1/workspace/login", headers={"X-Request-ID": "itest-audit-broken"})
    await _delete_audit_rows(["itest-audit-broken"])
    assert response.status_code == 201, "the business response stands"
    failure = next(line for line in json_log() if line.get("event") == "audit_write_failed")
    assert failure["level"] == "ERROR" and "CompileError" in failure["exception"]
    assert failure["request_id"] == "itest-audit-broken"


async def test_readiness_logs_an_outage_once_and_the_recovery_once(api, caplog, monkeypatch):
    import apps.api.main as main

    monkeypatch.setattr(main, "_database_ready", None)
    caplog.set_level(logging.INFO, logger="apps.api.main")
    async with httpx.AsyncClient(transport=ASGITransport(app=api), base_url="http://test") as client:
        monkeypatch.setenv("DATABASE_URL", UNREACHABLE_DATABASE_URL)
        statuses = [(await client.get("/health/ready")).status_code for _ in range(3)]
        monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
        statuses += [(await client.get("/health/ready")).status_code for _ in range(2)]
    assert statuses == [503, 503, 503, 200, 200]
    events = [getattr(record, "event", None) for record in caplog.records]
    assert events.count("database_unavailable") == 1
    assert events.count("database_ready") == 1
    outage = next(record for record in caplog.records if getattr(record, "event", None) == "database_unavailable")
    assert "nopass" not in JsonFormatter("api").format(outage)


def _cycle_kwargs(tmp_path) -> dict:
    return dict(
        raw_root=str(tmp_path),
        with_marts=False,
        with_webhook_retries=False,
        with_ckan_refresh=False,
        with_geospatial=False,
        with_competition=False,
        with_opportunity_scoring=False,
        geospatial_max_jobs=10,
        scoring_lookback_days=30,
        logical_timezone="Europe/Athens",
        with_web_intel=False,
        with_recalibration=False,
    )


async def test_nightly_cycle_reports_a_failed_step_and_emails_the_operator(smtp_sink, monkeypatch, tmp_path, caplog):
    from services.ingestion.orchestration import cli

    async def inspire_down(*args, **kwargs):
        raise RuntimeError("INSPIRE did not answer (test)")

    monkeypatch.setattr(cli, "default_jobs", lambda raw_root: ([], ["TEST source inactive: not configured"]))
    monkeypatch.setattr(cli, "refresh_inspire_reference_sources", inspire_down)
    monkeypatch.delenv("OPENSEARCH_URL", raising=False)
    caplog.set_level(logging.INFO)

    # No step may reach the internet: every httpx request not mocked here fails.
    with respx.mock(assert_all_called=False):
        report = await cli._run_scheduled_cycle(DATABASE_URL, **_cycle_kwargs(tmp_path))

    assert report is not None
    assert [failure.step for failure in report.failures] == ["INSPIRE references"], report.failures
    events = [(getattr(record, "event", None), getattr(record, "step", None)) for record in caplog.records]
    for step in ("acts grouped from their references", "provider enrichment queue", "data quality", "expired exports"):
        assert ("step_started", step) in events and ("step_finished", step) in events, step
    assert ("step_failed", "INSPIRE references") in events
    assert ("step_skipped", "search catalog refresh") in events
    finished = next(record for record in caplog.records if getattr(record, "event", None) == "cycle_finished")
    assert finished.failed_steps == ["INSPIRE references"]

    assert len(smtp_sink.messages) == 1
    recipients, message = smtp_sink.messages[0]
    assert recipients == ["ops@example.test"]
    assert message["Subject"] == "ProcIntel nightly update: 1 step failed"
    body = message.get_content().replace("\r\n", "\n")
    assert "- INSPIRE references: RuntimeError: INSPIRE did not answer (test)" in body
    assert "docker logs docker-ingestion-scheduler-1" in body


async def test_nightly_cycle_that_cannot_start_is_alerted_as_stopped(smtp_sink, monkeypatch, tmp_path, caplog):
    from services.ingestion.orchestration import cli

    monkeypatch.setattr(cli, "default_jobs", lambda raw_root: ([], []))
    caplog.set_level(logging.INFO)
    report = await cli._run_scheduled_cycle(UNREACHABLE_DATABASE_URL, **_cycle_kwargs(tmp_path))
    assert report is None
    crash = next(record for record in caplog.records if getattr(record, "event", None) == "cycle_crashed")
    assert crash.exc_info is not None
    assert smtp_sink.subjects() == ["ProcIntel nightly update stopped"]
    body = smtp_sink.messages[0][1].get_content().replace("\r\n", "\n")
    assert "nopass" not in body
    assert "start\ndocker-postgres-1 first" in body


async def test_maintenance_alerts_after_an_outage_and_sends_the_all_clear(smtp_sink, caplog):
    from packages.observability.logs import RepeatedFailure
    from services.alerts.ops_alerts import DatabaseWatch
    from services.product.maintenance import logger as maintenance_logger, run_watched_cycle

    caplog.set_level(logging.INFO)
    watch = DatabaseWatch(service="platform-maintenance", threshold=3)
    failures = RepeatedFailure(maintenance_logger, "maintenance cycle")
    results = []
    for _ in range(4):
        results.append(await run_watched_cycle(UNREACHABLE_DATABASE_URL, "run-forever", 10, watch=watch, failures=failures))
    assert smtp_sink.subjects() == ["ProcIntel: the database is unreachable (platform-maintenance)"]
    results.append(await run_watched_cycle(DATABASE_URL, "run-forever", 10, watch=watch, failures=failures))
    assert results == [False, False, False, False, True]
    assert smtp_sink.subjects() == [
        "ProcIntel: the database is unreachable (platform-maintenance)",
        "ProcIntel: the database is reachable again (platform-maintenance)",
    ]
    failed_lines = [record for record in caplog.records if getattr(record, "event", None) == "loop_failed"]
    assert len(failed_lines) == 1, "four failed cycles inside ten minutes write one line"
    assert any(getattr(record, "event", None) == "loop_recovered" for record in caplog.records)
