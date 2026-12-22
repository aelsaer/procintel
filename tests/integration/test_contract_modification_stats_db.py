"""contract_modification_stats: an amendment states the new total, not the increase."""

from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from packages.domain.tables import act_links, procurement_acts, procurement_processes, source_records
from services.analytics.risk_indicators import large_value_increase

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")

SIGNED = date(2026, 3, 2)


async def test_the_current_value_is_the_latest_amended_total_along_the_chain():
    engine = create_async_engine(DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1))
    acts: list[uuid.UUID] = []
    sources: list[uuid.UUID] = []
    processes: list[uuid.UUID] = []
    links: list[uuid.UUID] = []

    async def act(conn, process_id, amount: str, days: int) -> uuid.UUID:
        act_id, source_id = uuid.uuid4(), uuid.uuid4()
        await conn.execute(source_records.insert().values(
            id=source_id, source_system="KHMDHS", resource_type="contract", source_native_id=f"mod-{act_id}",
            content_sha256=uuid.uuid4().hex, payload_uri=f"test://{act_id}",
            fetched_at=datetime.now(timezone.utc), parse_status="PARSED",
        ))
        await conn.execute(procurement_acts.insert().values(
            id=act_id, process_id=process_id, act_type="CONTRACT", source_record_id=source_id,
            amount_net=Decimal(amount), submission_date=SIGNED + timedelta(days=days), title="Σύμβαση",
        ))
        acts.append(act_id)
        sources.append(source_id)
        return act_id

    async def contract(conn, amount: str) -> tuple[uuid.UUID, uuid.UUID]:
        process_id = uuid.uuid4()
        await conn.execute(procurement_processes.insert().values(
            id=process_id, public_id=f"mod-{process_id}", title="Τροποποιήσεις",
        ))
        processes.append(process_id)
        return process_id, await act(conn, process_id, amount, 0)

    async def amends(conn, newer: uuid.UUID, older: uuid.UUID) -> None:
        link_id = uuid.uuid4()
        await conn.execute(act_links.insert().values(
            id=link_id, from_act_id=newer, to_act_id=older, link_type="AMENDS", link_method="TEST",
            confidence=Decimal("1"), evidence={}, created_by="test",
        ))
        links.append(link_id)

    try:
        async with engine.begin() as conn:
            # 50,000 amended to 60,000, and that amendment amended to 70,000.
            chained_process, chained = await contract(conn, "50000")
            first = await act(conn, chained_process, "60000", 30)
            await amends(conn, first, chained)
            await amends(conn, await act(conn, chained_process, "70000", 60), first)
            # Two amendments of the same contract: the later total counts, not their sum.
            twice_process, twice = await contract(conn, "100000")
            await amends(conn, await act(conn, twice_process, "110000", 10), twice)
            await amends(conn, await act(conn, twice_process, "120000", 40), twice)
            # Published again with the same total: no increase.
            same_process, same = await contract(conn, "80000")
            await amends(conn, await act(conn, same_process, "80000", 5), same)
            # A total a hundred times off is a typing slip, not an amendment.
            slip_process, slip = await contract(conn, "5554394")
            await amends(conn, await act(conn, slip_process, "55543.94", 3), slip)
            await conn.execute(sa.text("REFRESH MATERIALIZED VIEW contract_modification_stats"))

            rows = {
                row.contract_act_id: row
                for row in (await conn.execute(sa.text(
                    "SELECT * FROM contract_modification_stats WHERE contract_act_id = ANY(:ids)"
                ), {"ids": [chained, twice, same, slip, first]})).all()
            }
            assert (rows[chained].current_value, rows[chained].value_uplift_ratio) == (Decimal("70000"), Decimal("0.4"))
            assert rows[chained].amendment_count == 1  # direct amendments, as before
            assert (rows[first].original_value, rows[first].current_value) == (Decimal("60000"), Decimal("70000"))
            assert (rows[twice].current_value, rows[twice].amendment_count) == (Decimal("120000"), 2)
            assert rows[twice].value_uplift_ratio == Decimal("0.2")
            assert rows[same].value_uplift_ratio == 0
            assert (rows[slip].current_value, rows[slip].value_uplift_ratio) == (Decimal("5554394"), 0)

            # None of them rose by half or more; adding the totals up made all four look like it.
            flagged = {item.subject["contract_act_id"] for item in await large_value_increase(conn, limit=500)}
            assert not flagged & {str(chained), str(twice), str(same), str(slip)}
    finally:
        async with engine.begin() as conn:
            await conn.execute(act_links.delete().where(act_links.c.id.in_(links)))
            await conn.execute(procurement_acts.delete().where(procurement_acts.c.id.in_(acts)))
            await conn.execute(procurement_processes.delete().where(procurement_processes.c.id.in_(processes)))
            await conn.execute(source_records.delete().where(source_records.c.id.in_(sources)))
            await conn.execute(sa.text("REFRESH MATERIALIZED VIEW contract_modification_stats"))
        await engine.dispose()
