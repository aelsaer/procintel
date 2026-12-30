"""One code version everywhere (plan item 0.4) against a real database:
each service's row, the app role's rights, and the maintenance check that
alerts when the services disagree.

Skipped unless $DATABASE_URL points at an isolated test database.
"""

from __future__ import annotations

import os

import httpx
import pytest
import respx
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from packages.observability.versions import VersionRecorder, note_version, recorded_versions
from services.alerts import ops_alerts
from services.alerts.email_delivery import SmtpConfig
from services.alerts.ops_alerts import OpsAlerter, VersionWatch
from services.product import maintenance

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


def _async(url: str) -> str:
    return url.replace("postgresql://", "postgresql+asyncpg://", 1)


@pytest.fixture
async def engine():
    engine = create_async_engine(_async(DATABASE_URL))
    async with engine.begin() as conn:
        await conn.execute(sa.text("DELETE FROM service_versions"))
    yield engine
    async with engine.begin() as conn:
        await conn.execute(sa.text("DELETE FROM service_versions"))
    await engine.dispose()


async def test_each_service_keeps_one_row_with_the_commit_of_its_last_start(engine, monkeypatch):
    monkeypatch.setenv("PROCINTEL_COMMIT", "57e1462")
    assert await note_version(engine, VersionRecorder("job-worker"))
    assert await note_version(engine, VersionRecorder("ingestion-scheduler"))
    # The worker restarts on new code: its row changes, nothing is added.
    monkeypatch.setenv("PROCINTEL_COMMIT", "50e5fb6a1b2c")
    assert await note_version(engine, VersionRecorder("job-worker"))
    async with engine.connect() as conn:
        assert await recorded_versions(conn) == {"job-worker": "50e5fb6a1b2c", "ingestion-scheduler": "57e1462"}
        # Only commits and "unknown" are stored.
        with pytest.raises(sa.exc.DBAPIError):
            await conn.execute(sa.text(
                "INSERT INTO service_versions(service, commit, started_at) VALUES ('web', 'main', now())"))


async def test_the_app_role_can_record_but_not_remove_versions(monkeypatch):
    app_url = os.environ.get("PROCINTEL_APP_DATABASE_URL")
    if not app_url:
        pytest.skip("PROCINTEL_APP_DATABASE_URL is not set")
    monkeypatch.setenv("PROCINTEL_COMMIT", "50e5fb6")
    app_engine = create_async_engine(_async(app_url))
    try:
        assert await note_version(app_engine, VersionRecorder("api"))
        monkeypatch.setenv("PROCINTEL_COMMIT", "60f6fc7")
        restarted = VersionRecorder("api")
        assert await note_version(app_engine, restarted)  # a restart updates the row
        assert await note_version(app_engine, restarted)  # and writes once
        async with app_engine.connect() as conn:
            assert (await recorded_versions(conn))["api"] == "60f6fc7"
            with pytest.raises(sa.exc.DBAPIError):
                await conn.execute(sa.text("DELETE FROM service_versions"))
    finally:
        await app_engine.dispose()
        owner = create_async_engine(_async(DATABASE_URL))
        async with owner.begin() as conn:
            await conn.execute(sa.text("DELETE FROM service_versions"))
        await owner.dispose()


@respx.mock
async def test_maintenance_alerts_when_the_scheduler_was_left_on_old_code(engine, monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr(ops_alerts, "_send_sync",
                        lambda config, *, to_address, subject, body: sent.append({"subject": subject, "body": body}))
    alerter = OpsAlerter(recipients=["ops@example.test"], smtp_config=SmtpConfig(host="smtp.test", port=25, use_tls=False))

    # The scheduler started yesterday on the old commit; the rest was deployed today.
    monkeypatch.setenv("PROCINTEL_COMMIT", "57e1462")
    await note_version(engine, VersionRecorder("ingestion-scheduler"))
    monkeypatch.setenv("PROCINTEL_COMMIT", "50e5fb6")
    await note_version(engine, VersionRecorder("job-worker"))
    for url in ("http://api:8000/health", "http://web:3000/health"):
        respx.get(url).mock(return_value=httpx.Response(200, json={"status": "ok", "commit": "50e5fb6"}))

    check = maintenance.VersionCheck(watch=VersionWatch(threshold=2, alerter=alerter))
    async with engine.connect() as conn, httpx.AsyncClient() as client:
        await maintenance.check_versions(conn, client, check)
        assert sent == []  # could be a deploy in progress
        await maintenance.check_versions(conn, client, check)
        assert len(sent) == 1
        assert ("api, web, job-worker, platform-maintenance: 50e5fb6; ingestion-scheduler: 57e1462"
                in sent[0]["body"])
        assert (await recorded_versions(conn))["platform-maintenance"] == "50e5fb6"

        # The scheduler is redeployed: the all-clear follows.
        await note_version(engine, VersionRecorder("ingestion-scheduler"))
        await maintenance.check_versions(conn, client, check)
    assert [message["subject"] for message in sent] == [
        "ProcIntel: the services run different code",
        "ProcIntel: every service runs the same code again",
    ]
