"""A tender's items against signed contracts for the same items: other buyers
(the market) and the buyer's own last price kept apart, only contracts signed
before the tender, categories with scattered prices left out."""

from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from packages.domain.tables import (
    entities,
    procurement_acts,
    procurement_line_items,
    procurement_processes,
    source_records,
)
from services.analytics.unit_prices import tender_unit_prices
from services.product.verdict import TenderFacts, _at_what_price

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")

TENDER_DAY = date(2026, 10, 1)


async def test_the_tenders_items_are_priced_from_earlier_contracts() -> None:
    engine = create_async_engine(DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1))
    token = uuid.uuid4().hex[:10]
    source = uuid.uuid4()
    buyers = [uuid.uuid4() for _ in range(4)]  # buyers[0] runs the tender
    processes: list[uuid.UUID] = []

    def spec(name: str) -> str:
        return f"{token}-{name}"

    async def act(conn, *, buyer, act_type, day, lines) -> uuid.UUID:
        process, act_id = uuid.uuid4(), uuid.uuid4()
        processes.append(process)
        await conn.execute(procurement_processes.insert().values(
            id=process, public_id=f"items-{process}", title=f"Είδη {token}", buyer_entity_id=buyer,
        ))
        await conn.execute(procurement_acts.insert().values(
            id=act_id, process_id=process, act_type=act_type, title=f"Είδη {token}", publication_date=day,
            submission_date=day, amount_net=Decimal("1000"), source_record_id=source,
        ))
        await conn.execute(procurement_line_items.insert(), [
            {"id": uuid.uuid4(), "act_id": act_id, "source_record_id": source, "source_line_id": str(n),
             "description": name, "specification_key": spec(name), "cpv_code": "33141110", "unit": "EA",
             "quantity": Decimal("10"), "unit_price": Decimal(price), "currency": "EUR", "evidence": {}}
            for n, (name, price) in enumerate(lines)
        ])
        return process

    try:
        async with engine.begin() as conn:
            await conn.execute(source_records.insert().values(
                id=source, source_system="KHMDHS", resource_type="contract", source_native_id=token,
                content_sha256=uuid.uuid4().hex * 2, payload_uri=f"test://{token}",
                fetched_at=datetime.now(timezone.utc), license_code="TEST", attribution_text="Items fixture",
                parse_status="PARSED",
            ))
            await conn.execute(entities.insert(), [
                {"id": buyer, "entity_type": "PUBLIC_BODY", "canonical_name": f"Νοσοκομείο {n} {token}",
                 "normalized_name": f"νοσοκομειο {n} {token}"} for n, buyer in enumerate(buyers)
            ])
            before = TENDER_DAY - timedelta(days=60)
            # Gauze from three other hospitals at 80, 85 and 90; the tender says 100.
            for buyer, price in zip(buyers[1:], ("80", "85", "90")):
                await act(conn, buyer=buyer, act_type="CONTRACT", day=before, lines=[("ΓΑΖΑ", price)])
            # Signed after the tender: does not count.
            await act(conn, buyer=buyers[1], act_type="CONTRACT", day=TENDER_DAY + timedelta(days=5),
                      lines=[("ΓΑΖΑ", "10")])
            # Gloves only from the same hospital (95, then 97): its own last price, not the market.
            await act(conn, buyer=buyers[0], act_type="CONTRACT", day=before - timedelta(days=100),
                      lines=[("ΓΑΝΤΙΑ", "95")])
            await act(conn, buyer=buyers[0], act_type="CONTRACT", day=before, lines=[("ΓΑΝΤΙΑ", "97")])
            # "Υλικά" is a category: prices 10, 50 and 300 at three hospitals.
            for buyer, price in zip(buyers[1:], ("10", "50", "300")):
                await act(conn, buyer=buyer, act_type="CONTRACT", day=before, lines=[("ΥΛΙΚΑ", price)])
            tender = await act(conn, buyer=buyers[0], act_type="NOTICE", day=TENDER_DAY,
                               lines=[("ΓΑΖΑ", "100"), ("ΓΑΝΤΙΑ", "100"), ("ΥΛΙΚΑ", "40"), ("ΑΓΝΩΣΤΟ", "5")])

        async with engine.connect() as conn:
            result = await tender_unit_prices(conn, tender)
        assert result is not None and result["as_of"] == TENDER_DAY.isoformat()
        assert (result["items"], result["compared"]) == (4, 1)
        gauze = result["lines"][0]
        assert (gauze["description"], gauze["contracts"], gauze["buyers"]) == ("ΓΑΖΑ", 3, 3)
        assert gauze["difference_pct"] == pytest.approx(-15.0)
        assert result["bought_before"] == 1
        gloves = result["bought_before_lines"][0]
        assert (gloves["description"], gloves["last_price"]) == ("ΓΑΝΤΙΑ", 97.0)

        answer = _at_what_price(TenderFacts(now=datetime.now(timezone.utc), unit_prices=result), None)
        assert answer.answer == (
            "Για 1 από τα 4 είδη, άλλοι φορείς πλήρωσαν σε συμβάσεις στο διάμεσο 15% κάτω από την τιμή "
            "του προϋπολογισμού εδώ. Ο ίδιος φορέας είχε αγοράσει 1 από τα είδη με σύμβαση· η τελευταία τιμή "
            "του ήταν στο διάμεσο 3% κάτω από την τιμή εδώ."
        )
    finally:
        async with engine.begin() as conn:
            acts = sa.select(procurement_acts.c.id).where(procurement_acts.c.process_id.in_(processes))
            await conn.execute(procurement_line_items.delete().where(procurement_line_items.c.act_id.in_(acts)))
            await conn.execute(procurement_acts.delete().where(procurement_acts.c.process_id.in_(processes)))
            await conn.execute(procurement_processes.delete().where(procurement_processes.c.id.in_(processes)))
            await conn.execute(entities.delete().where(entities.c.id.in_(buyers)))
            await conn.execute(source_records.delete().where(source_records.c.id == source))
        await engine.dispose()
