"""A company's amounts as ΚΗΜΔΗΣ records them, on a real database.

ΚΗΜΔΗΣ puts the act's total including VAT on the supplier, while every market
answer counts amounts before VAT: the company counts take the act's total before
VAT. A tender with lots keeps every signed lot's contract, and an award for a lot
nobody has signed yet still counts for its company, unless a contract repeats its
amount (the same lot under another company record)."""

from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timezone

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from packages.domain.tables import (
    act_cpv_codes,
    act_parties,
    entities,
    procurement_acts,
    procurement_processes,
    source_records,
)
from services.analytics import top_suppliers as ts
from services.analytics.market_scope import Scope
from services.analytics.records import company_record, market_summary

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


async def test_company_amounts_before_vat_and_unsigned_lots(monkeypatch):
    token = f"ownamt{uuid.uuid4().hex[:10]}"
    cpv = f"99{uuid.uuid4().int % 10**5:05d}1"
    source_id = uuid.uuid4()
    buyer, signed, unsigned, duplicate, gross_only = (uuid.uuid4() for _ in range(5))
    processes: list[uuid.UUID] = []
    acts: list[uuid.UUID] = []
    engine = create_async_engine(DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1))
    day = date(2026, 6, 1)

    async def act(conn, process_id, act_type, *, net, gross, supplier, party_amount):
        act_id = uuid.uuid4()
        await conn.execute(procurement_acts.insert().values(
            id=act_id, process_id=process_id, act_type=act_type, title=f"Έργο {token}", publication_date=day,
            submission_date=day, amount_net=net, amount_gross=gross, source_record_id=source_id,
        ))
        await conn.execute(act_cpv_codes.insert().values(
            act_id=act_id, cpv_code=cpv, is_primary=True, source_record_id=source_id,
        ))
        await conn.execute(act_parties.insert().values(
            id=uuid.uuid4(), act_id=act_id, entity_id=supplier, party_role="SUPPLIER", amount=party_amount,
            source_record_id=source_id,
        ))
        acts.append(act_id)

    async def process(conn):
        process_id = uuid.uuid4()
        await conn.execute(procurement_processes.insert().values(
            id=process_id, public_id=f"{token}-{process_id}", title=f"Έργο {token}", buyer_entity_id=buyer,
        ))
        processes.append(process_id)
        return process_id

    try:
        async with engine.begin() as conn:
            await conn.execute(source_records.insert().values(
                id=source_id, source_system="TEST", resource_type="OWN_AMOUNTS", source_native_id=token,
                content_sha256=uuid.uuid4().hex * 2, payload_uri=f"test://{token}",
                fetched_at=datetime.now(timezone.utc), parse_status="PARSED",
            ))
            await conn.execute(sa.text(
                "INSERT INTO cpv_codes (code, prefix_2, prefix_3, prefix_4, prefix_5, description_el) "
                "VALUES (:code, LEFT(:code, 2), LEFT(:code, 3), LEFT(:code, 4), LEFT(:code, 5), :description)"
            ), {"code": cpv, "description": f"Υπηρεσίες {token}"})
            await conn.execute(entities.insert(), [
                {"id": buyer, "entity_type": "PUBLIC_ORGANIZATION", "canonical_name": f"{token} Δήμος",
                 "normalized_name": f"{token.upper()} ΔΗΜΟΣ"},
                {"id": signed, "entity_type": "COMPANY", "canonical_name": f"{token} ΥΠΟΓΡΑΦΗ ΑΕ",
                 "normalized_name": f"{token} υπογραφη αε"},
                {"id": unsigned, "entity_type": "COMPANY", "canonical_name": f"{token} ΤΜΗΜΑ ΑΕ",
                 "normalized_name": f"{token} τμημα αε"},
                {"id": duplicate, "entity_type": "COMPANY", "canonical_name": f"{token} ΔΙΠΛΗ ΑΕ",
                 "normalized_name": f"{token} διπλη αε"},
                {"id": gross_only, "entity_type": "COMPANY", "canonical_name": f"{token} ΜΙΚΤΑ ΑΕ",
                 "normalized_name": f"{token} μικτα αε"},
            ])
            # A tender with three lots: lot 1 signed (the supplier carries the total with VAT);
            # lot 2 awarded, not signed yet; an award repeating lot 1's amount under another
            # company record, which must not count twice.
            lots = await process(conn)
            await act(conn, lots, "AWARD", net=200_000, gross=248_000, supplier=signed, party_amount=248_000)
            await act(conn, lots, "CONTRACT", net=200_000, gross=248_000, supplier=signed, party_amount=248_000)
            await act(conn, lots, "AWARD", net=50_000, gross=62_000, supplier=unsigned, party_amount=62_000)
            await act(conn, lots, "AWARD", net=200_000, gross=248_000, supplier=duplicate, party_amount=248_000)
            # One contract whose only amount is the total with VAT: that is what there is.
            single = await process(conn)
            await act(conn, single, "CONTRACT", net=None, gross=12_400, supplier=gross_only, party_amount=12_400)

        async with engine.connect() as conn:
            assert await company_record(conn, str(signed), breakdowns=False) == {
                "tenders": 1, "value": 200_000, "buyers": 1, "by_buyer": [], "by_cpv": [], "by_region": [],
                "by_cpv_region": []}
            unsigned_record = await company_record(conn, str(unsigned))
            assert (unsigned_record["tenders"], unsigned_record["value"]) == (1, 50_000)
            assert unsigned_record["by_buyer"][0]["value"] == 50_000
            assert (await company_record(conn, str(duplicate), breakdowns=False))["tenders"] == 0
            assert (await company_record(conn, str(gross_only), breakdowns=False))["value"] == 12_400

            ranked = await ts.top_suppliers(conn, cpv_likes=[f"{cpv}%"], order=ts.VALUE, limit=10, public=False)
            assert [(row["canonical_name"], row["contracts"], row["recorded_value"]) for row in ranked] == [
                (f"{token} ΥΠΟΓΡΑΦΗ ΑΕ", 1, 200_000),
                (f"{token} ΤΜΗΜΑ ΑΕ", 1, 50_000),
                (f"{token} ΜΙΚΤΑ ΑΕ", 1, 12_400),
            ]

            # The buyer's market: two tenders; the signed lot, the unsigned lot and the small contract.
            total = (await market_summary(conn, Scope(buyer_id=str(buyer))))["overall"]
            assert (total["tenders"], total["recorded_value"]) == (2, 262_400)

        monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
        monkeypatch.setenv("PROCINTEL_DEV_AUTH", "1")
        from apps.api.main import app

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            page = await client.get(f"/v1/companies/{signed}")
            lot_page = await client.get(f"/v1/companies/{unsigned}")
        assert page.status_code == 200, page.text
        assert (page.json()["contract_count"], float(page.json()["total_public_sector_value"])) == (1, 200_000)
        assert (lot_page.json()["contract_count"], float(lot_page.json()["total_public_sector_value"])) == (1, 50_000)
    finally:
        async with engine.begin() as conn:
            for table in (act_parties, act_cpv_codes):
                await conn.execute(table.delete().where(table.c.act_id.in_(acts)))
            await conn.execute(procurement_acts.delete().where(procurement_acts.c.id.in_(acts)))
            await conn.execute(procurement_processes.delete().where(procurement_processes.c.id.in_(processes)))
            await conn.execute(entities.delete().where(
                entities.c.id.in_([buyer, signed, unsigned, duplicate, gross_only])))
            await conn.execute(sa.text("DELETE FROM cpv_codes WHERE code = :code"), {"code": cpv})
            await conn.execute(sa.delete(source_records).where(source_records.c.id == source_id))
        await engine.dispose()
