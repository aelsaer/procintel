"""One code version everywhere (plan item 0.4): what each service reports,
the comparison, the operator alert, and the scheduler's cycle marker."""

from __future__ import annotations

import logging

import httpx
import pytest
import respx

from packages.observability import versions
from packages.observability.versions import VersionRecorder, clean_commit, current_commit, mismatch
from services.alerts import ops_alerts
from services.alerts.email_delivery import SmtpConfig
from services.alerts.ops_alerts import OpsAlerter, VersionWatch
from services.ingestion.orchestration import cli
from services.product import maintenance

SMTP = SmtpConfig(host="smtp.example.test", port=25, use_tls=False)
SAME = {service: "50e5fb6" for service in versions.SERVICES}


@pytest.fixture
def sent(monkeypatch):
    messages: list[dict] = []

    def fake_send(config, *, to_address, subject, body):
        messages.append({"subject": subject, "body": body})

    monkeypatch.setattr(ops_alerts, "_send_sync", fake_send)
    return messages


def _alerter() -> OpsAlerter:
    return OpsAlerter(recipients=["ops@example.test"], smtp_config=SMTP)


def test_the_commit_comes_from_the_build_and_nothing_else(monkeypatch):
    monkeypatch.delenv("PROCINTEL_COMMIT", raising=False)
    assert current_commit() == "unknown"
    monkeypatch.setenv("PROCINTEL_COMMIT", " 50E5FB6A1B2C\n")
    assert current_commit() == "50e5fb6a1b2c"
    for odd in ("50e5", "main", "50e5fb6; rm -rf /", "g" * 12):
        monkeypatch.setenv("PROCINTEL_COMMIT", odd)
        assert current_commit() == "unknown"
    assert clean_commit("unknown") == "unknown"
    assert clean_commit(None) is None and clean_commit(7) is None and clean_commit("<b>") is None


def test_services_on_the_same_commit_agree():
    assert mismatch(SAME) is None
    # A service that is stopped or not answering is not a disagreement.
    assert mismatch({**SAME, "web": None, "ingestion-scheduler": None}) is None
    assert mismatch({}) is None
    # Every image built by hand without the commit: nothing to compare.
    assert mismatch({service: "unknown" for service in versions.SERVICES}) is None


def test_the_odd_one_out_is_named_after_the_majority():
    text = mismatch({**SAME, "ingestion-scheduler": "57e1462", "web": None})
    assert text == ("api, job-worker, platform-maintenance: 50e5fb6; ingestion-scheduler: 57e1462; "
                    "not reported: web")
    # An image built without the commit beside deployed ones is how a hand
    # rebuild of one service shows up.
    assert mismatch({**SAME, "api": "unknown"}) == (
        "web, job-worker, ingestion-scheduler, platform-maintenance: 50e5fb6; api: unknown")
    # Services outside the five are ignored (a removed service's old row).
    assert mismatch({**SAME, "old-worker": "1234567"}) is None


async def test_the_alert_waits_out_a_deploy_then_fires_once_and_clears(sent):
    watch = VersionWatch(threshold=2, alerter=_alerter())
    behind = {**SAME, "job-worker": "57e1462"}
    assert await watch.check(behind) is None  # a deploy restarts services one by one
    assert await watch.check(SAME) is None  # ... and then they agree: nothing was sent
    assert sent == []

    assert await watch.check(behind) is None
    alert = await watch.check(behind)
    assert alert is not None and alert.emailed
    assert await watch.check(behind) is None  # once per disagreement
    assert sent[0]["subject"] == "ProcIntel: the services run different code"
    assert "job-worker: 57e1462" in sent[0]["body"] and "infra/server/deploy.sh" in sent[0]["body"]

    # A different disagreement is a new alert, once it lasts.
    other = {**SAME, "web": "1111111"}
    await watch.check(other)
    await watch.check(other)
    assert len(sent) == 2 and "web: 1111111" in sent[1]["body"]

    cleared = await watch.check(SAME)
    assert cleared is not None
    assert sent[2]["subject"] == "ProcIntel: every service runs the same code again"
    assert await watch.check(SAME) is None and len(sent) == 3


class _Conn:
    def __init__(self, fail: Exception | None = None) -> None:
        self.fail = fail
        self.executed: list[dict] = []
        self.commits = self.rollbacks = 0

    async def execute(self, statement, params=None):
        if self.fail is not None:
            raise self.fail
        self.executed.append(params)

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1


async def test_the_recorder_writes_once_and_retries_quietly_until_it_can(monkeypatch, caplog):
    monkeypatch.setenv("PROCINTEL_COMMIT", "50e5fb6")
    caplog.set_level(logging.DEBUG, logger="procintel.versions")
    recorder = VersionRecorder("job-worker")
    broken = _Conn(fail=RuntimeError('relation "service_versions" does not exist'))
    assert await recorder.ensure(broken) is False
    assert await recorder.ensure(broken) is False
    assert broken.rollbacks == 2
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1  # not one per cycle

    conn = _Conn()
    assert await recorder.ensure(conn) is True
    assert await recorder.ensure(conn) is True
    assert len(conn.executed) == 1 and conn.commits == 1
    assert conn.executed[0]["service"] == "job-worker" and conn.executed[0]["commit"] == "50e5fb6"


def test_the_cycle_marker_is_there_only_while_a_cycle_runs(tmp_path, monkeypatch):
    marker = tmp_path / "nightly-running"
    monkeypatch.setattr(cli, "CYCLE_MARKER", marker)
    cli._mark_cycle(True)
    assert marker.read_text().startswith("20")
    cli._mark_cycle(False)
    assert not marker.exists()
    cli._mark_cycle(False)  # nothing to remove is fine


async def test_a_crashed_cycle_leaves_no_marker(tmp_path, monkeypatch):
    marker = tmp_path / "nightly-running"
    monkeypatch.setattr(cli, "CYCLE_MARKER", marker)
    seen = []

    async def crashing_cycle(*args, **kwargs):
        seen.append(marker.exists())
        raise RuntimeError("KHMDHS rate limited")

    class _Alerter:
        async def send_async(self, *args, **kwargs):
            return None

    monkeypatch.setattr(cli, "_run_once", crashing_cycle)
    monkeypatch.setattr(cli, "default_alerter", lambda: _Alerter())
    assert await cli._run_scheduled_cycle("postgresql://x/y", "/raw") is None
    assert seen == [True] and not marker.exists()


@respx.mock
async def test_maintenance_compares_live_answers_with_the_recorded_rows(monkeypatch, sent):
    monkeypatch.setenv("PROCINTEL_COMMIT", "50e5fb6")
    rows = {"api": "57e1462", "job-worker": "50e5fb6", "ingestion-scheduler": "57e1462",
            "platform-maintenance": "57e1462"}

    async def fake_rows(conn):
        return dict(rows)

    monkeypatch.setattr(maintenance, "recorded_versions", fake_rows)
    respx.get("http://api:8000/health").mock(return_value=httpx.Response(200, json={"status": "ok", "commit": "50e5fb6"}))
    respx.get("http://web:3000/health").mock(side_effect=httpx.ConnectError("refused"))
    check = maintenance.VersionCheck(watch=VersionWatch(threshold=1, alerter=_alerter()))
    conn = _Conn()
    async with httpx.AsyncClient() as client:
        await maintenance.check_versions(conn, client, check)
    # The API's live answer replaces its old row, this service reports itself,
    # the web that does not answer is left out; the scheduler is behind.
    assert check.recorder.recorded
    assert len(sent) == 1
    assert "api, job-worker, platform-maintenance: 50e5fb6; ingestion-scheduler: 57e1462; not reported: web" \
        in sent[0]["body"]
