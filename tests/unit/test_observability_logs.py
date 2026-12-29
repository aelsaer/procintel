"""packages/observability/logs.py: one JSON line per record, secrets hidden,
request IDs carried, repeated failures throttled."""

from __future__ import annotations

import io
import json
import logging

import pytest

from packages.observability.logs import (
    JsonFormatter,
    RepeatedFailure,
    TextFormatter,
    configure_logging,
    redact,
    request_id_var,
    tenant_id_var,
)


def _record(message: str, *args, level=logging.INFO, exc_info=None, **extra) -> logging.LogRecord:
    record = logging.getLogger("procintel.test").makeRecord(
        "procintel.test", level, __file__, 1, message, args, exc_info
    )
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_json_line_has_time_level_service_logger_message_and_fields():
    line = JsonFormatter("scheduler").format(_record("step %s done", "marts", event="step_finished", duration_s=1.5))
    entry = json.loads(line)
    assert entry["level"] == "INFO"
    assert entry["service"] == "scheduler"
    assert entry["logger"] == "procintel.test"
    assert entry["message"] == "step marts done"
    assert entry["event"] == "step_finished"
    assert entry["duration_s"] == 1.5
    assert entry["time"].endswith("Z") and "T" in entry["time"]
    assert "\n" not in line


def test_json_line_carries_request_and_tenant_from_context():
    request_token = request_id_var.set("req-123")
    tenant_token = tenant_id_var.set("00000000-0000-0000-0000-000000000101")
    try:
        entry = json.loads(JsonFormatter("api").format(_record("hello")))
    finally:
        request_id_var.reset(request_token)
        tenant_id_var.reset(tenant_token)
    assert entry["request_id"] == "req-123"
    assert entry["tenant_id"] == "00000000-0000-0000-0000-000000000101"
    assert "request_id" not in json.loads(JsonFormatter("api").format(_record("after")))


def test_traceback_stays_on_one_line_and_is_scrubbed():
    try:
        raise RuntimeError("connect to postgresql://procintel:s3cret-pass@postgres:5432/db failed")
    except RuntimeError:
        import sys

        line = JsonFormatter("api").format(_record("boom", level=logging.ERROR, exc_info=sys.exc_info()))
    entry = json.loads(line)
    assert "\n" not in line
    assert "Traceback" in entry["exception"]
    assert "s3cret-pass" not in line
    assert "postgresql://procintel:<hidden>@postgres" in entry["exception"]


@pytest.mark.parametrize(
    ("raw", "secret"),
    [
        ("postgresql+asyncpg://user:p%40ss-word@db:5432/x", "p%40ss-word"),
        ("Authorization: Bearer eyJhbGciOiJSUzI1NiJ9.payload.sig", "eyJhbGciOiJSUzI1NiJ9"),
        ("key pk_00000000-0000-0000-0000-000000000101_Zm9vYmFyYmF6cXV4", "Zm9vYmFyYmF6cXV4"),
        ("openai sk-proj-abcdefghijklmnop1234", "abcdefghijklmnop1234"),
        ("https://api.example/x?api_key=ABCDEF123456&q=1", "ABCDEF123456"),
        ('{"password": "hunter22"}', "hunter22"),
        ("SMTP_PASSWORD=topsecret9", "topsecret9"),
        ("client_secret: 'abcd-efgh'", "abcd-efgh"),
    ],
)
def test_redact_hides_credentials(raw, secret):
    hidden = redact(raw)
    assert secret not in hidden
    assert "<hidden>" in hidden


def test_redact_leaves_ordinary_text_alone():
    text = "KHMDHS/ALL/GLOBAL: FAILED on 2026-12-16..2026-12-28 -> HTTP 502; password authentication failed"
    assert redact(text) == text


def test_secrets_in_extra_fields_are_hidden_and_json_stays_valid():
    line = JsonFormatter("api").format(
        _record(
            "configured",
            details={"url": "postgresql://u:pa\"ss@h/db", "nested": ["token=abcdef123", 'say "hi"\\']},
        )
    )
    entry = json.loads(line)
    assert entry["details"]["url"] == "postgresql://u:<hidden>@h/db"
    assert entry["details"]["nested"] == ["token=<hidden>", 'say "hi"\\']


def test_empty_extra_fields_are_left_out():
    entry = json.loads(JsonFormatter("api").format(_record("x", tenant_id=None, path="/v1/x")))
    assert "tenant_id" not in entry
    assert entry["path"] == "/v1/x"


def test_text_format_is_one_readable_line():
    line = TextFormatter("worker").format(_record("durable jobs: %d", 3, event="durable_jobs"))
    assert " INFO    worker procintel.test: durable jobs: 3 [event=durable_jobs]" in line


def test_configure_logging_replaces_its_own_handler_and_routes_uvicorn(monkeypatch):
    root = logging.getLogger()
    before = [handler for handler in root.handlers if not getattr(handler, "_procintel", False)]
    stream = io.StringIO()
    try:
        configure_logging("api", fmt="json", level="INFO", stream=io.StringIO())
        handler = configure_logging("api", fmt="json", level="INFO", stream=stream)
        ours = [h for h in root.handlers if getattr(h, "_procintel", False)]
        assert ours == [handler]
        logging.getLogger("uvicorn.error").info("Application startup complete.")
        logging.getLogger("uvicorn.access").info("127.0.0.1 - GET /health 200")
        logging.getLogger("httpx").info("HTTP Request: GET https://x?api_key=1")
        lines = [json.loads(line) for line in stream.getvalue().splitlines()]
        assert [line["message"] for line in lines] == ["Application startup complete."]
        assert lines[0]["service"] == "api"
    finally:
        root.removeHandler(handler)
        assert [h for h in root.handlers if not getattr(h, "_procintel", False)] == before


def test_console_handler_follows_the_current_stdout(capsys):
    handler = configure_logging("scheduler", fmt="text")
    try:
        logging.getLogger("procintel.scheduler").info("next daily ingestion")
        assert "next daily ingestion" in capsys.readouterr().out
    finally:
        logging.getLogger().removeHandler(handler)


def test_repeated_failure_logs_first_then_once_per_interval_then_recovery(caplog):
    now = [0.0]
    failures = RepeatedFailure(logging.getLogger("procintel.test"), "worker cycle", interval_seconds=600, clock=lambda: now[0])
    caplog.set_level(logging.INFO, logger="procintel.test")
    assert failures.failed(OSError("db down")) is True
    for second in range(5, 600, 5):
        now[0] = float(second)
        assert failures.failed(OSError("db down")) is False
    now[0] = 600.0
    assert failures.failed(OSError("db down")) is True
    failures.ok()
    messages = [record.getMessage() for record in caplog.records]
    assert messages[0] == "worker cycle: FAILED -> OSError: db down"
    assert caplog.records[0].exc_info is not None
    assert messages[1] == "worker cycle: FAILED -> OSError: db down (121 failures in a row)"
    assert caplog.records[1].exc_info is None
    assert messages[2] == "worker cycle: working again after 121 failed attempt(s)"
    failures.ok()
    assert len(caplog.records) == 3
