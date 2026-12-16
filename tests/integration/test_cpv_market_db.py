"""compute_cpv_market end to end on process_rollups."""

from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from packages.domain.tables import (
    act_cpv_codes,
    act_locations,
    act_parties,
    entities,
    procurement_acts,
    procurement_processes,
    source_records,
)
from services.analytics.cpv_market import compute_cpv_market

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


async def test_market_leaderboard_succession_and_cutoff():
    engine = create_async_engine(DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1))
    buyer, a, b = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    cpv = f"77{uuid.uuid4().int % 100:02d}1100-4"   # unique 4-digit market per run
    created: list[tuple[uuid.UUID, uuid.UUID, uuid.UUID]] = []
    as_of = date(2026, 9, 1)
    try:
        async with engine.begin() as conn:
            await conn.execute(entities.insert(), [
                {"id": buyer, "entity_type": "PUBLIC_BODY", "canonical_name": "Δήμος Αγοράς", "normalized_name": "δημος αγορας"},
                {"id": a, "entity_type": "COMPANY", "canonical_name": "Alpha ΑΕ", "normalized_name": "alpha αε"},
                {"id": b, "entity_type": "COMPANY", "canonical_name": "Beta,,ΟΕ", "normalized_name": "beta οε"},
            ])
            # A, A, B at the same buyer and CPV; then one award after the cut-off.
            for offset, supplier, value in ((120, a, "10000"), (90, a, "20000"), (60, b, "50000"), (-10, b, "90000")):
                process_id, act_id, source_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
                await conn.execute(source_records.insert().values(
                    id=source_id, source_system="TEST", resource_type="auction", source_native_id=str(act_id),
                    content_sha256=uuid.uuid4().hex, payload_uri=f"test://{act_id}",
                    fetched_at=datetime.now(timezone.utc), parse_status="PARSED"))
                await conn.execute(procurement_processes.insert().values(
                    id=process_id, public_id=f"market-{process_id}", title="Market test", buyer_entity_id=buyer))
                await conn.execute(procurement_acts.insert().values(
                    id=act_id, process_id=process_id, act_type="AWARD", source_record_id=source_id,
                    submission_date=as_of - timedelta(days=offset), amount_net=Decimal(value),
                    procedure_type="Απευθείας ανάθεση"))
                await conn.execute(act_cpv_codes.insert().values(act_id=act_id, cpv_code=cpv, is_primary=True,
                                                                 source_record_id=source_id))
                await conn.execute(act_locations.insert().values(id=uuid.uuid4(), act_id=act_id, nuts_code="EL431",
                                                                 place_text="Ηράκλειο", source_record_id=source_id))
                await conn.execute(act_parties.insert().values(id=uuid.uuid4(), act_id=act_id, entity_id=supplier,
                                                               party_role="SUPPLIER", source_record_id=source_id))
                created.append((process_id, act_id, source_id))
            await conn.execute(sa.text("REFRESH MATERIALIZED VIEW process_rollups"))

            market = await compute_cpv_market(conn, cpv[:4], nuts="EL43", as_of=as_of)
            assert market["summary"]["awards"] == 3                       # the later award is excluded
            assert Decimal(str(market["summary"]["value"])) == Decimal("80000")
            assert [leader["supplier_name"] for leader in market["leaders"]] == ["Beta ΟΕ", "Alpha ΑΕ"]  # by money
            assert market["leaders"][1]["wins"] == 2
            assert (market["succession"]["transitions"], market["succession"]["kept"]) == (2, 1)
            assert market["succession"]["takeovers"][0]["to_name"] == "Beta ΟΕ"
            assert market["buyers"][0]["buyer_name"] == "Δήμος Αγοράς"
            assert market["summary"]["non_competitive_share_pct"] is None  # fewer than 5 awards

            for process_id, act_id, source_id in created:
                for table in (act_parties, act_locations, act_cpv_codes):
                    await conn.execute(table.delete().where(table.c.act_id == act_id))
                await conn.execute(procurement_acts.delete().where(procurement_acts.c.id == act_id))
                await conn.execute(procurement_processes.delete().where(procurement_processes.c.id == process_id))
                await conn.execute(source_records.delete().where(source_records.c.id == source_id))
            await conn.execute(entities.delete().where(entities.c.id.in_([buyer, a, b])))
            await conn.execute(sa.text("REFRESH MATERIALIZED VIEW process_rollups"))
    finally:
        await engine.dispose()
