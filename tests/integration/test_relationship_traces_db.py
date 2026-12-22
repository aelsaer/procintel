"""Relationship traces end to end on process_rollups, and their measurement."""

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
    act_links,
    act_parties,
    entities,
    procurement_acts,
    procurement_processes,
    source_records,
)
from services.analytics.backtests import odds as backtest
from services.analytics.backtests.relationship_traces import collect
from services.analytics.bid_signals import COMPETITIVE_GROUP
from services.analytics.relationship_traces import load_traces

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")

AS_OF = date(2026, 3, 17)
OPEN = "Ανοιχτή διαδικασία"


class Builder:
    def __init__(self, conn, cpv: str):
        self.conn, self.cpv = conn, cpv
        self.processes: list[uuid.UUID] = []
        self.acts: list[uuid.UUID] = []
        self.sources: list[uuid.UUID] = []
        self.links: list[uuid.UUID] = []

    async def act(self, process_id, act_type, day, *, amount="50000", supplier=None, details=None) -> uuid.UUID:
        act_id, source_id = uuid.uuid4(), uuid.uuid4()
        await self.conn.execute(source_records.insert().values(
            id=source_id, source_system="TEST", resource_type="contract", source_native_id=str(act_id),
            content_sha256=uuid.uuid4().hex, payload_uri=f"test://{act_id}",
            fetched_at=datetime.now(timezone.utc), parse_status="PARSED",
        ))
        await self.conn.execute(procurement_acts.insert().values(
            id=act_id, process_id=process_id, act_type=act_type, source_record_id=source_id, submission_date=day,
            amount_net=Decimal(amount), procedure_type=OPEN, source_details=details or {},
        ))
        await self.conn.execute(act_cpv_codes.insert().values(act_id=act_id, cpv_code=self.cpv, is_primary=True,
                                                              source_record_id=source_id))
        if supplier is not None:
            await self.conn.execute(act_parties.insert().values(
                id=uuid.uuid4(), act_id=act_id, entity_id=supplier, party_role="SUPPLIER", source_record_id=source_id,
            ))
        self.acts.append(act_id)
        self.sources.append(source_id)
        return act_id

    async def award(self, buyer, supplier, days_before, *, bids=None, amended_on=None) -> uuid.UUID:
        """An awarded tender; with `bids` also a contract, and with `amended_on`
        an amendment raising it from 50,000 to 60,000 on that day."""
        process_id = uuid.uuid4()
        await self.conn.execute(procurement_processes.insert().values(
            id=process_id, public_id=f"traces-{process_id}", title="Traces test", buyer_entity_id=buyer,
        ))
        self.processes.append(process_id)
        day = AS_OF - timedelta(days=days_before)
        await self.act(process_id, "AWARD", day, supplier=supplier)
        if bids is not None:
            contract = await self.act(process_id, "CONTRACT", day, supplier=supplier,
                                      details={"max_bids_submitted": str(bids)})
            if amended_on is not None:
                amendment = await self.act(process_id, "CONTRACT", amended_on, amount="60000")
                link_id = uuid.uuid4()
                await self.conn.execute(act_links.insert().values(
                    id=link_id, from_act_id=amendment, to_act_id=contract, link_type="AMENDS",
                    link_method="TEST", confidence=Decimal("1"), evidence={}, created_by="test",
                ))
                self.links.append(link_id)
        return process_id

    async def remove(self):
        await self.conn.execute(act_links.delete().where(act_links.c.id.in_(self.links)))
        for table in (act_parties, act_cpv_codes):
            await self.conn.execute(table.delete().where(table.c.act_id.in_(self.acts)))
        await self.conn.execute(procurement_acts.delete().where(procurement_acts.c.id.in_(self.acts)))
        await self.conn.execute(procurement_processes.delete().where(procurement_processes.c.id.in_(self.processes)))
        await self.conn.execute(source_records.delete().where(source_records.c.id.in_(self.sources)))


async def test_traces_and_their_measurement_use_only_what_was_known_before_the_award():
    engine = create_async_engine(DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1))
    measured = backtest.read_only_engine(DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1))
    buyer, elsewhere, usual, other = (uuid.uuid4() for _ in range(4))
    cpv = f"72{uuid.uuid4().int % 1_000_000:06d}-1"
    builder: Builder | None = None
    try:
        async with engine.begin() as conn:
            await conn.execute(entities.insert(), [
                {"id": buyer, "entity_type": "PUBLIC_BODY", "canonical_name": "Δήμος Ιχνών",
                 "normalized_name": "δημος ιχνων"},
                {"id": elsewhere, "entity_type": "PUBLIC_BODY", "canonical_name": "Δήμος Αλλού",
                 "normalized_name": "δημος αλλου"},
                {"id": usual, "entity_type": "COMPANY", "canonical_name": "Συνήθης ΑΕ", "normalized_name": "συνηθης αε"},
                {"id": other, "entity_type": "COMPANY", "canonical_name": "Άλλη ΙΚΕ", "normalized_name": "αλλη ικε"},
            ])
            builder = Builder(conn, cpv)
            # Amended up before the date: counts. Amended after it: does not.
            await builder.award(buyer, usual, 300, bids=1, amended_on=AS_OF - timedelta(days=250))
            await builder.award(buyer, usual, 240, bids=1, amended_on=AS_OF + timedelta(days=10))
            await builder.award(buyer, usual, 180, bids=2)
            await builder.award(buyer, usual, 120, bids=1)
            await builder.award(buyer, usual, 60, bids=1)
            await builder.award(buyer, other, 200, bids=3)
            await builder.award(elsewhere, usual, 100)
            target = await builder.award(buyer, usual, 0)
            await builder.award(buyer, usual, -30, bids=1)  # after the date
            await conn.execute(sa.text("REFRESH MATERIALIZED VIEW process_rollups"))

            traces = await load_traces(conn, buyer_id=buyer, supplier_id=usual, cpv4=cpv[:4],
                                       since=AS_OF - timedelta(days=365), as_of=AS_OF, exclude_process=target)
            assert traces.supplier is not None
            assert (traces.supplier.awards, traces.supplier.awards_here) == (6, 5)
            assert (traces.supplier.class_buyers, traces.supplier.buyers) == (2, 2)
            assert (traces.buyer_awards, traces.buyer_class_to_supplier) == (6, 5)
            assert (traces.single_bid, traces.competitive_with_bids) == (4, 6)
            assert (traces.amended_up, traces.contracts) == (1, 6)
            assert (traces.supplier_amended_up_here, traces.supplier_contracts_here) == (1, 5)
            features = traces.features()
            assert features["supplier_dependency_pct"] == pytest.approx(83.3)
            assert features["home_pct"] == pytest.approx(83.3)
            assert features["single_bid_pct"] == pytest.approx(66.7)
            assert features["amended_up_pct"] == pytest.approx(16.7)

        # The measurement: the same award judged as of its date, with the
        # verdict's usual supplier (W-01) as the company the traces are about.
        sample = backtest.Sample(since=AS_OF, until=AS_OF, procedures=COMPETITIVE_GROUP, limit=50)
        records = {r.process_id: r for r in await collect(measured, sample)}
        record = records[str(target)]
        assert record.incumbent_known and record.incumbent_kept and not record.newcomer_won
        assert record.features["supplier_dependency_pct"] is not None
        assert record.features["single_bid_pct"] == pytest.approx(66.7)
        assert record.features["supplier_amended_up_pct"] == pytest.approx(20.0)
    finally:
        async with engine.begin() as conn:
            if builder is not None:
                builder.conn = conn
                await builder.remove()
            await conn.execute(entities.delete().where(entities.c.id.in_([buyer, elsewhere, usual, other])))
            await conn.execute(sa.text("REFRESH MATERIALIZED VIEW process_rollups"))
        await measured.dispose()
        await engine.dispose()
