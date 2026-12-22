"""compute_bid_signals end to end on process_rollups, including the as-of rule."""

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
from services.analytics.bid_signals import COMPUTABLE, compute_bid_signals

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")

NOTICE_DAY = date(2026, 5, 1)


async def _process(conn, *, buyer, cpv, act_type, day, supplier=None, procedure=None, created) -> uuid.UUID:
    process_id, act_id, source_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await conn.execute(source_records.insert().values(
        id=source_id, source_system="TEST", resource_type="contract", source_native_id=str(act_id),
        content_sha256=uuid.uuid4().hex, payload_uri=f"test://{act_id}",
        fetched_at=datetime.now(timezone.utc), parse_status="PARSED",
    ))
    await conn.execute(procurement_processes.insert().values(
        id=process_id, public_id=f"signals-{process_id}", title="Signals test", buyer_entity_id=buyer,
    ))
    values = {"submission_date": day, "amount_net": Decimal("50000"), "procedure_type": procedure}
    if act_type == "NOTICE":
        values.update(publication_date=day, submission_deadline=datetime.combine(
            day + timedelta(days=10), datetime.min.time(), tzinfo=timezone.utc))
    await conn.execute(procurement_acts.insert().values(
        id=act_id, process_id=process_id, act_type=act_type, source_record_id=source_id, **values,
    ))
    await conn.execute(act_cpv_codes.insert().values(act_id=act_id, cpv_code=cpv, is_primary=True,
                                                     source_record_id=source_id))
    await conn.execute(act_locations.insert().values(id=uuid.uuid4(), act_id=act_id, nuts_code="EL431",
                                                     place_text="Heraklion", source_record_id=source_id))
    if supplier is not None:
        await conn.execute(act_parties.insert().values(id=uuid.uuid4(), act_id=act_id, entity_id=supplier,
                                                       party_role="SUPPLIER", source_record_id=source_id))
    created.append((process_id, act_id, source_id))
    return process_id


async def test_incumbent_and_group_use_only_awards_before_the_tender():
    engine = create_async_engine(DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1))
    buyer, a, b, c = (uuid.uuid4() for _ in range(4))
    cpv = f"39{uuid.uuid4().int % 1_000_000:06d}-1"
    created: list[tuple[uuid.UUID, uuid.UUID, uuid.UUID]] = []
    try:
        async with engine.begin() as conn:
            await conn.execute(entities.insert(), [
                {"id": buyer, "entity_type": "PUBLIC_BODY", "canonical_name": "Δήμος Τεστ", "normalized_name": "δημος τεστ"},
                {"id": a, "entity_type": "COMPANY", "canonical_name": "ACME ΑΕ", "normalized_name": "acme αε"},
                {"id": b, "entity_type": "COMPANY", "canonical_name": "Beta ΙΚΕ", "normalized_name": "beta ικε"},
                {"id": c, "entity_type": "COMPANY", "canonical_name": "Later ΟΕ", "normalized_name": "later οε"},
            ])
            for offset, supplier in ((300, b), (250, a), (200, a), (150, a), (100, a), (50, a)):
                await _process(conn, buyer=buyer, cpv=cpv, act_type="AWARD",
                               day=NOTICE_DAY - timedelta(days=offset), supplier=supplier, created=created)
            # Direct awards to the same company: nobody competed, so they are
            # not in the group, but the buyer's habit still shows in W-01.
            for offset in (240, 140, 40):
                await _process(conn, buyer=buyer, cpv=cpv, act_type="AWARD", procedure="Απευθείας ανάθεση",
                               day=NOTICE_DAY - timedelta(days=offset), supplier=a, created=created)
            # Awarded after the tender was published: must not count.
            await _process(conn, buyer=buyer, cpv=cpv, act_type="AWARD",
                           day=NOTICE_DAY + timedelta(days=20), supplier=c, created=created)
            target = await _process(conn, buyer=buyer, cpv=cpv, act_type="NOTICE", day=NOTICE_DAY, created=created)
            await conn.execute(sa.text("REFRESH MATERIALIZED VIEW process_rollups"))

            result = await compute_bid_signals(conn, target)
            assert result is not None and result.as_of == NOTICE_DAY
            assert result.group == f"CPV {cpv[:4]} · EL43 · διαγωνισμοί"
            assert (result.group_size, result.group_procedures) == (6, "COMPETITIVE")
            by_code = {signal.code: signal for signal in result.signals}
            assert by_code["W-01"].status == COMPUTABLE
            assert by_code["W-01"].value["supplier_name"] == "ACME ΑΕ"
            assert (by_code["W-01"].value["streak"], by_code["W-01"].value["wins"]) == (8, 8)
            assert by_code["W-02"].value["top_share_pct"] == pytest.approx(83.3)
            assert "Later ΟΕ" not in str(result.as_dict())
            rivals = by_code["W-06"].value["competitors"]
            assert [r["supplier_name"] for r in rivals] == ["ACME ΑΕ", "Beta ΙΚΕ"]
            assert rivals[0]["won_at_buyer"] is True and rivals[0]["wins"] == 5

            # Three direct awards are too few, so a direct-award invitation is
            # compared with every procedure, and says so.
            invitation = await _process(conn, buyer=buyer, cpv=cpv, act_type="NOTICE", day=NOTICE_DAY,
                                        procedure="Απευθείας ανάθεση", created=created)
            await conn.execute(sa.text("REFRESH MATERIALIZED VIEW process_rollups"))
            mixed = await compute_bid_signals(conn, invitation)
            assert mixed is not None
            assert (mixed.group_size, mixed.group_procedures) == (9, "ALL")
            assert mixed.group.endswith("όλες οι διαδικασίες")

            # The buyer has bought this kind of work before; never anything in
            # another field, so a notice there is a first purchase.
            assert result.first_purchase is False
            elsewhere = await _process(conn, buyer=buyer, cpv=f"45{cpv[2:]}", act_type="NOTICE", day=NOTICE_DAY,
                                       created=created)
            await conn.execute(sa.text("REFRESH MATERIALIZED VIEW process_rollups"))
            first = await compute_bid_signals(conn, elsewhere)
            assert first is not None and first.first_purchase is True
            assert next(s for s in first.signals if s.code == "W-01").status != COMPUTABLE

            for process_id, act_id, source_id in created:
                for table in (act_parties, act_locations, act_cpv_codes):
                    await conn.execute(table.delete().where(table.c.act_id == act_id))
                await conn.execute(procurement_acts.delete().where(procurement_acts.c.id == act_id))
                await conn.execute(procurement_processes.delete().where(procurement_processes.c.id == process_id))
                await conn.execute(source_records.delete().where(source_records.c.id == source_id))
            await conn.execute(entities.delete().where(entities.c.id.in_([buyer, a, b, c])))
            await conn.execute(sa.text("REFRESH MATERIALIZED VIEW process_rollups"))
    finally:
        await engine.dispose()
