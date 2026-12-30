"""Operator alerts (services/alerts/ops_alerts.py) and the nightly step report
(services/ingestion/orchestration/report.py)."""

from __future__ import annotations

import logging

import pytest

from services.alerts import ops_alerts
from services.alerts.email_delivery import SmtpConfig
from services.alerts.ops_alerts import DatabaseWatch, OpsAlerter
from services.ingestion.orchestration.report import CycleReport, ProgressTicker

SMTP = SmtpConfig(host="smtp.example.test", port=25, use_tls=False)


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def sent(monkeypatch):
    messages: list[dict] = []

    def fake_send(config, *, to_address, subject, body):
        messages.append({"to": to_address, "subject": subject, "body": body, "host": config.host})

    monkeypatch.setattr(ops_alerts, "_send_sync", fake_send)
    return messages


def test_alert_without_recipient_is_logged_only(sent, caplog, monkeypatch):
    monkeypatch.delenv("PROCINTEL_OPS_ALERT_EMAIL", raising=False)
    caplog.set_level(logging.INFO, logger="procintel.ops_alerts")
    result = OpsAlerter(smtp_config=SMTP).send("ProcIntel nightly update: 1 step failed", "- KHMDHS: HTTP 502", key="k")
    assert result.emailed is False and result.reason == "PROCINTEL_OPS_ALERT_EMAIL is not set"
    assert sent == []
    record = caplog.records[0]
    assert record.levelno == logging.ERROR and record.event == "ops_alert" and record.details == "- KHMDHS: HTTP 502"


def test_alert_is_emailed_once_per_cooldown_and_secrets_are_hidden(sent):
    clock = _Clock()
    alerter = OpsAlerter(recipients=["ops@example.test"], smtp_config=SMTP, cooldown_seconds=3600, clock=clock)
    body = "failed: postgresql://procintel:hunter2@postgres:5432/db"
    assert alerter.send("subject", body, key="nightly").emailed is True
    clock.now = 1800
    repeat = alerter.send("subject", body, key="nightly")
    assert repeat.emailed is False and repeat.reason == "cooldown"
    assert alerter.send("other", "x", key="other").emailed is True
    clock.now = 3601
    assert alerter.send("subject", body, key="nightly").emailed is True
    assert [message["subject"] for message in sent] == ["subject", "other", "subject"]
    assert "hunter2" not in sent[0]["body"] and "<hidden>" in sent[0]["body"]


def test_alert_reads_recipients_and_smtp_from_the_environment(sent, monkeypatch):
    monkeypatch.setenv("PROCINTEL_OPS_ALERT_EMAIL", "a@example.test, b@example.test")
    monkeypatch.setenv("SMTP_HOST", "mail.example.test")
    assert OpsAlerter().send("s", "b", key="k").emailed is True
    assert [(message["to"], message["host"]) for message in sent] == [
        ("a@example.test", "mail.example.test"),
        ("b@example.test", "mail.example.test"),
    ]


def test_alert_without_smtp_host_or_with_a_bad_address_is_not_sent(sent, monkeypatch):
    monkeypatch.delenv("SMTP_HOST", raising=False)
    assert OpsAlerter(recipients=["ops@example.test"]).send("s", "b", key="k").reason.startswith("SMTP_HOST")
    assert OpsAlerter(recipients=["not an address"], smtp_config=SMTP).send("s", "b", key="k").reason == (
        "invalid recipient address"
    )
    assert sent == []


def test_smtp_failure_never_raises(monkeypatch, caplog):
    def broken(*args, **kwargs):
        raise ConnectionRefusedError("no mail server")

    monkeypatch.setattr(ops_alerts, "_send_sync", broken)
    result = OpsAlerter(recipients=["ops@example.test"], smtp_config=SMTP).send("s", "b", key="k")
    assert result.emailed is False and result.reason == "ConnectionRefusedError"
    assert any(getattr(record, "event", "") == "ops_alert_not_emailed" for record in caplog.records)


async def test_database_watch_alerts_once_after_threshold_then_sends_the_all_clear(sent):
    clock = _Clock()
    alerter = OpsAlerter(recipients=["ops@example.test"], smtp_config=SMTP, cooldown_seconds=6 * 3600, clock=clock)
    watch = DatabaseWatch(service="platform-maintenance", threshold=3, alerter=alerter, clock=clock)
    error = OSError("[Errno -2] Name or service not known")
    assert await watch.failed(error) is None
    clock.now = 300
    assert await watch.failed(error) is None
    clock.now = 600
    first = await watch.failed(error)
    assert first is not None and first.emailed
    clock.now = 900
    assert await watch.failed(error) is None  # one alert per outage
    clock.now = 1200
    recovered = await watch.ok()
    assert recovered is not None and recovered.emailed
    assert [message["subject"] for message in sent] == [
        "ProcIntel: the database is unreachable (platform-maintenance)",
        "ProcIntel: the database is reachable again (platform-maintenance)",
    ]
    assert "3 cycles in a row (about 10 minutes)" in sent[0]["body"]
    assert "after about 20 minutes" in sent[1]["body"]

    # A second outage an hour later is reported although the cooldown has not run out.
    clock.now = 4800
    for _ in range(3):
        await watch.failed(error)
    clock.now = 5100
    await watch.ok()
    assert len(sent) == 4


async def test_database_watch_short_blip_sends_nothing(sent, caplog):
    caplog.set_level(logging.INFO, logger="procintel.ops_alerts")
    alerter = OpsAlerter(recipients=["ops@example.test"], smtp_config=SMTP)
    watch = DatabaseWatch(service="platform-maintenance", threshold=3, alerter=alerter)
    await watch.failed(OSError("starting"))
    assert await watch.ok() is None
    assert sent == []
    assert any(getattr(record, "event", "") == "database_ready" for record in caplog.records)


def test_cycle_report_logs_start_finish_duration_and_collects_failures(caplog):
    caplog.set_level(logging.INFO, logger="procintel.scheduler")
    clock = _Clock()
    report = CycleReport(clock=clock)
    report.start("mart refresh")
    clock.now = 95.0
    report.ok("mart refresh", "refreshed=3 of 3")
    report.start("INSPIRE references")
    clock.now = 100.0
    report.failed("INSPIRE references", TimeoutError("ktimatologio did not answer"))
    report.failed("KHMDHS/ALL/GLOBAL", "on 2026-12-16..2026-12-28: HTTP 502")
    report.skipped("search catalog refresh", "inactive: OPENSEARCH_URL is not set")
    clock.now = 3725.0
    failures = report.finish()

    messages = [record.getMessage() for record in caplog.records]
    assert messages[0] == "daily ingestion cycle: started"
    assert "mart refresh: refreshed=3 of 3 (1 min 35 s)" in messages
    assert "INSPIRE references: FAILED -> TimeoutError: ktimatologio did not answer (5.0 s)" in messages
    assert messages[-1] == (
        "daily ingestion cycle: finished in 1 h 2 min with 2 failed step(s): INSPIRE references, KHMDHS/ALL/GLOBAL"
    )
    assert caplog.records[-1].levelno == logging.ERROR
    assert caplog.records[-1].failed_steps == ["INSPIRE references", "KHMDHS/ALL/GLOBAL"]
    assert [failure.step for failure in failures] == ["INSPIRE references", "KHMDHS/ALL/GLOBAL"]

    subject, body = report.alert_text()
    assert subject == "ProcIntel nightly update: 2 steps failed"
    assert "2 of 3 reported steps failed" in body
    assert "- KHMDHS/ALL/GLOBAL: on 2026-12-16..2026-12-28: HTTP 502" in body


def test_cycle_report_without_failures_finishes_at_info(caplog):
    caplog.set_level(logging.INFO, logger="procintel.scheduler")
    report = CycleReport()
    report.ok("expired exports", "cleaned=0")
    assert report.finish() == []
    assert caplog.records[-1].levelno == logging.INFO
    assert caplog.records[-1].getMessage().endswith("no step failed")


def test_progress_ticker_writes_at_most_one_line_per_interval(caplog):
    caplog.set_level(logging.INFO, logger="procintel.scheduler")
    clock = _Clock()
    ticker = ProgressTicker("provider enrichment queue", interval_seconds=300, clock=clock)
    written = []
    for second in range(0, 1201, 10):
        clock.now = float(second)
        written.append(ticker.tick(claimed=second, failed=0))
    assert sum(written) == 4
    assert caplog.records[0].getMessage() == (
        "provider enrichment queue: still running after 5 min 0 s: claimed=300 failed=0"
    )
    assert caplog.records[0].count_claimed == 300


def test_maintenance_treats_all_zero_results_as_idle():
    from services.product.maintenance import _did_something

    assert _did_something(0) is False
    assert _did_something({"sent": 0, "failed": 0}) is False
    assert _did_something({"sent": 0, "failed": 2}) is True
    assert _did_something(None) is False
    assert _did_something([]) is False


def test_cycle_report_names_the_steps_still_running():
    clock = _Clock()
    report = CycleReport(clock=clock)
    report.start("source downloads")
    clock.now = 5
    report.start("tracked tender changes")
    assert report.running_steps() == ["source downloads", "tracked tender changes"]
    report.ok("source downloads")
    assert report.running_steps() == ["tracked tender changes"]


async def test_a_step_over_its_time_limit_is_stopped_and_reported(monkeypatch):
    import asyncio

    from services.ingestion.orchestration import cli

    class _Conn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class _Engine:
        def connect(self):
            return _Conn()

    class _CycleConn:
        committed = 0

        def in_transaction(self):
            return True

        async def commit(self):
            self.committed += 1

    async def slow(step_conn):
        await asyncio.sleep(5)

    async def quick(step_conn):
        return "done"

    async def own_timeout(step_conn):
        raise TimeoutError("the body's own timeout")

    monkeypatch.setitem(cli.STEP_TIME_LIMITS_MINUTES, "search catalog refresh", 0.001)
    cycle_conn = _CycleConn()
    with pytest.raises(cli.StepTimeLimitError, match="limit; the rest waits for the next night"):
        await cli._within_limit(_Engine(), "search catalog refresh", slow, cycle_conn=cycle_conn)
    assert cycle_conn.committed == 1
    assert await cli._within_limit(_Engine(), "search catalog refresh", quick) == "done"
    # A TimeoutError of the step itself is not mistaken for the limit.
    with pytest.raises(TimeoutError, match="own timeout"):
        await cli._within_limit(_Engine(), "search catalog refresh", own_timeout)


async def test_a_cycle_past_six_hours_tells_the_operator_where_it_is(sent, monkeypatch):
    from services.ingestion.orchestration import cli

    alerter = OpsAlerter(recipients=["ops@example.test"], smtp_config=SMTP)
    monkeypatch.setattr(cli, "default_alerter", lambda: alerter)
    report = CycleReport(clock=_Clock())
    report.start("source downloads")
    await cli._watch_overrun(report, 0)
    assert [message["subject"] for message in sent] == ["ProcIntel nightly update is taking too long"]
    assert "Still running: source downloads." in sent[0]["body"]
