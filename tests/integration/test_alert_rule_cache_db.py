"""Alerts for ingested acts with one rule read per run (0.1, `AlertRuleCache`).

Before, each act entered every workspace, loaded the act again and re-read
that workspace's rules. Now the rules are read once per run, the act once,
and only workspaces with a matching rule are entered. This checks the
result is the same: the right workspace gets the event, the others don't,
nothing fires twice, a paused rule stays quiet, and a rule made during a run
counts from the next one.

Skipped automatically unless $DATABASE_URL is set.
"""

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from packages.domain.tables import alert_events, alert_rules, tenants, users
from services.alerts.delivery import LogDeliveryChannel
from services.alerts.evaluate import AlertRuleCache, evaluate_and_fire_all_tenants
from services.ingestion.connectors.khmdhs.db_writer import ingest_khmdhs_record

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL not set — see module docstring")

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "khmdhs" / "contract_sample.json"
SEED_RECORD = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["data"][0]


def _asyncpg_url() -> str:
    url = DATABASE_URL
    if url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + url[len("postgresql://") :]
    return url


async def _ingest(conn, cpv: str):
    record = dict(SEED_RECORD)
    record["referenceNumber"] = f"25SYMV{uuid.uuid4().int % 1_000_000_000:09d}"
    record["cpvItems"] = [cpv]
    result = await ingest_khmdhs_record(
        conn,
        resource="contract",
        raw_record=record,
        payload_uri=f"mem://{uuid.uuid4()}",
        content_sha256=f"sha-{uuid.uuid4()}",
        http_status=200,
        fetched_at=datetime.now(timezone.utc),
    )
    await conn.commit()
    return result.act_upsert


async def _workspace(conn, name: str) -> tuple[uuid.UUID, uuid.UUID]:
    tenant_id, user_id = uuid.uuid4(), uuid.uuid4()
    await conn.execute(tenants.insert().values(id=tenant_id, name=name))
    await conn.execute(users.insert().values(id=user_id, email=f"{uuid.uuid4()}@example.test"))
    return tenant_id, user_id


async def _rule(conn, tenant_id, user_id, *, cpv: str, active: bool = True, events=("contract.created",)):
    rule_id = uuid.uuid4()
    await conn.execute(
        alert_rules.insert().values(
            id=rule_id,
            tenant_id=tenant_id,
            user_id=user_id,
            name=f"rule {cpv}",
            event_types=list(events),
            filters={"cpv_prefix": cpv},
            schedule="IMMEDIATE",
            delivery_channels=["IN_APP"],
            is_active=active,
        )
    )
    return rule_id


async def _events(conn, rule_id) -> list:
    return (await conn.execute(select(alert_events).where(alert_events.c.alert_rule_id == rule_id))).all()


async def test_one_rule_read_per_run_alerts_only_the_matching_workspaces():
    engine = create_async_engine(_asyncpg_url())
    channel = LogDeliveryChannel()
    cpv = f"97{uuid.uuid4().int % 1_000_000:06d}"
    other_cpv = f"96{uuid.uuid4().int % 1_000_000:06d}"
    try:
        async with engine.connect() as conn:
            first_tenant, first_user = await _workspace(conn, "first")
            second_tenant, second_user = await _workspace(conn, "second")
            third_tenant, third_user = await _workspace(conn, "third")
            matching = await _rule(conn, first_tenant, first_user, cpv=cpv)
            other_field = await _rule(conn, second_tenant, second_user, cpv=other_cpv)
            paused = await _rule(conn, third_tenant, third_user, cpv=cpv, active=False)
            other_event = await _rule(conn, third_tenant, third_user, cpv=cpv, events=("opportunity.created",))
            await conn.commit()

            cache = AlertRuleCache()
            act = await _ingest(conn, cpv)
            fired = await evaluate_and_fire_all_tenants(
                conn, act_upsert=act, delivery_channel=channel, rule_cache=cache
            )
            assert fired == 1
            events = await _events(conn, matching)
            assert [event.event_type for event in events] == ["contract.created"]
            assert events[0].canonical_object_id == act.act_id
            assert events[0].payload["title"]
            for quiet in (other_field, paused, other_event):
                assert await _events(conn, quiet) == []

            # The same act again: deduplicated, nothing new.
            assert (
                await evaluate_and_fire_all_tenants(
                    conn, act_upsert=act, delivery_channel=channel, rule_cache=cache
                )
                == 0
            )

            # A rule made during the run counts from the next run.
            late = await _rule(conn, second_tenant, second_user, cpv=cpv)
            await conn.commit()
            second_act = await _ingest(conn, cpv)
            assert (
                await evaluate_and_fire_all_tenants(
                    conn, act_upsert=second_act, delivery_channel=channel, rule_cache=cache
                )
                == 1
            )
            assert await _events(conn, late) == []
            third_act = await _ingest(conn, cpv)
            assert (
                await evaluate_and_fire_all_tenants(
                    conn, act_upsert=third_act, delivery_channel=channel, rule_cache=AlertRuleCache()
                )
                == 2
            )
            assert len(await _events(conn, late)) == 1
            assert len(await _events(conn, matching)) == 3

            # No workspace is left set on the connection for the next step.
            setting = (
                await conn.execute(sa.text("SELECT current_setting('app.tenant_id', true)"))
            ).scalar_one_or_none()
            assert not setting
    finally:
        await engine.dispose()
