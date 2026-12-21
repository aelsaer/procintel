"""The price check leaves out awards that only repeat the budget, and uses the
signed contract when it shows the real price, in the tender page and the market page."""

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
from services.analytics.bid_signals import compute_bid_signals
from services.analytics.cpv_market import compute_cpv_market

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")

NOTICE_DAY = date(2026, 5, 1)
BUDGET = Decimal("100000")


async def test_budget_copied_awards_are_left_out_of_the_price_check() -> None:
    engine = create_async_engine(DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1))
    buyer = uuid.uuid4()
    suppliers = [uuid.uuid4() for _ in range(3)]
    cpv = f"48{uuid.uuid4().int % 1_000_000:06d}"
    source = uuid.uuid4()
    processes: list[uuid.UUID] = []
    acts: list[uuid.UUID] = []

    async def tender(day: date, award: Decimal | None, contract: Decimal | None = None, index: int = 0) -> uuid.UUID:
        process = uuid.uuid4()
        processes.append(process)
        await conn.execute(procurement_processes.insert().values(
            id=process, public_id=f"price-{process}", title="Price test", buyer_entity_id=buyer,
        ))
        rows = [("NOTICE", BUDGET, day - timedelta(days=40) if award is not None else day)]
        if award is not None:
            rows.append(("AWARD", award, day))
        if contract is not None:
            rows.append(("CONTRACT", contract, day + timedelta(days=10)))
        for act_type, amount, when in rows:
            act = uuid.uuid4()
            acts.append(act)
            await conn.execute(procurement_acts.insert().values(
                id=act, process_id=process, act_type=act_type, source_record_id=source, submission_date=when,
                publication_date=when, amount_net=amount, procedure_type="Ανοικτή διαδικασία",
                submission_deadline=datetime.combine(when + timedelta(days=20), datetime.min.time(),
                                                     tzinfo=timezone.utc) if act_type == "NOTICE" else None,
            ))
            await conn.execute(act_cpv_codes.insert().values(act_id=act, cpv_code=cpv, is_primary=True,
                                                             source_record_id=source))
            await conn.execute(act_locations.insert().values(id=uuid.uuid4(), act_id=act, nuts_code="EL303",
                                                             place_text="Αθήνα", source_record_id=source))
            if act_type != "NOTICE":
                await conn.execute(act_parties.insert().values(
                    id=uuid.uuid4(), act_id=act, entity_id=suppliers[index % 3], party_role="SUPPLIER",
                    source_record_id=source,
                ))
        return process

    try:
        async with engine.begin() as conn:
            await conn.execute(source_records.insert().values(
                id=source, source_system="TEST", resource_type="contract", source_native_id=str(source),
                content_sha256=uuid.uuid4().hex, payload_uri=f"test://{source}",
                fetched_at=datetime.now(timezone.utc), parse_status="PARSED",
            ))
            await conn.execute(entities.insert(), [
                {"id": buyer, "entity_type": "PUBLIC_BODY", "canonical_name": "Φορέας Τιμών",
                 "normalized_name": "φορεας τιμων"},
                *({"id": s, "entity_type": "COMPANY", "canonical_name": f"Εταιρεία {n} ΑΕ",
                   "normalized_name": f"εταιρεια {n} αε"} for n, s in enumerate(suppliers)),
            ])
            # Six real prices: 8, 10, 15, 5, 20 and 12% below the budget.
            for n, award in enumerate(("92000", "90000", "85000", "95000", "80000", "88000")):
                await tender(NOTICE_DAY - timedelta(days=30 * (n + 1)), Decimal(award), index=n)
            # Three awards of exactly the budget, one with a contract at 70,000: its real price.
            for n, contract in enumerate((None, None, Decimal("70000"))):
                await tender(NOTICE_DAY - timedelta(days=15 + 30 * n), BUDGET, contract, index=n)
            # A fourth whose contract also states the budget: not a price either.
            await tender(NOTICE_DAY - timedelta(days=200), BUDGET, BUDGET, index=1)
            target = await tender(NOTICE_DAY, None)
            await conn.execute(sa.text("REFRESH MATERIALIZED VIEW process_rollups"))

            result = await compute_bid_signals(conn, target)
            price = next(signal for signal in result.signals if signal.code == "P-01")
            assert price.sample == 7  # six awards and the contract
            assert price.value["at_budget"] == 3
            assert price.value["median"] == pytest.approx(12.0)
            assert "Σε άλλους 3 η κατακύρωση γράφει ακριβώς τον προϋπολογισμό" in price.explanation

            market = await compute_cpv_market(conn, cpv[:8], as_of=NOTICE_DAY + timedelta(days=1), min_sample=5)
            summary = market["summary"]
            assert (summary["discount_sample"], summary["discount_at_budget"]) == (7, 3)
            assert summary["discount"]["median"] == pytest.approx(12.0)
    finally:
        async with engine.begin() as conn:
            for table in (act_parties, act_locations, act_cpv_codes):
                await conn.execute(table.delete().where(table.c.act_id.in_(acts)))
            await conn.execute(procurement_acts.delete().where(procurement_acts.c.id.in_(acts)))
            await conn.execute(procurement_processes.delete().where(procurement_processes.c.id.in_(processes)))
            await conn.execute(entities.delete().where(entities.c.id.in_([buyer, *suppliers])))
            await conn.execute(source_records.delete().where(source_records.c.id == source))
            await conn.execute(sa.text("REFRESH MATERIALIZED VIEW process_rollups"))
        await engine.dispose()
