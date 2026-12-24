"""A company's contract list comes a page at a time, newest first, without payments.

Large suppliers have thousands of records; the company page showed them all at once
(Uni Systems: a page 226,898 px tall)."""

from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api.main import app
from packages.domain.tables import act_identifiers, act_parties, entities, procurement_acts, source_records

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


async def test_company_contracts_are_paged_newest_first_without_payments() -> None:
    engine = create_async_engine((DATABASE_URL or "").replace("postgresql://", "postgresql+asyncpg://", 1))
    token = f"cpage{uuid.uuid4().hex[:8]}"
    source, company = uuid.uuid4(), uuid.uuid4()
    first_day = date(2026, 1, 5)
    # 30 awards and contracts on successive days, plus 5 payments that must not be listed.
    kinds = ["AWARD" if index % 2 else "CONTRACT" for index in range(30)] + ["PAYMENT"] * 5
    acts = [uuid.uuid4() for _ in kinds]
    try:
        async with engine.begin() as conn:
            await conn.execute(source_records.insert().values(
                id=source, source_system="TEST", resource_type="COMPANY_PAGE", source_native_id=token,
                content_sha256=uuid.uuid4().hex * 2, payload_uri=f"test://{token}",
                fetched_at=datetime.now(timezone.utc), parse_status="PARSED",
            ))
            await conn.execute(entities.insert().values(
                id=company, entity_type="COMPANY", canonical_name=f"Εταιρεία {token}", normalized_name=f"εταιρεια {token}",
            ))
            await conn.execute(procurement_acts.insert(), [
                {"id": act_id, "act_type": kind, "title": f"{token} {index:02d}", "amount_net": 1000 + index,
                 "decision_date": first_day + timedelta(days=index), "source_record_id": source}
                for index, (act_id, kind) in enumerate(zip(acts, kinds))
            ])
            await conn.execute(act_parties.insert(), [
                {"id": uuid.uuid4(), "act_id": act_id, "entity_id": company, "party_role": "SUPPLIER",
                 "source_record_id": source}
                for act_id in acts
            ])

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            first = (await client.get(f"/v1/companies/{company}/contracts")).json()
            assert first["total"] == 30 and first["limit"] == 25 and first["offset"] == 0
            titles = [row["title"] for row in first["contracts"]]
            # Newest first; the payments (indexes 30–34, the newest) are not there.
            assert titles == [f"{token} {index:02d}" for index in range(29, 4, -1)]
            assert first["contracts"][0]["event_date"] == str(first_day + timedelta(days=29))

            rest = (await client.get(f"/v1/companies/{company}/contracts", params={"offset": 25})).json()
            assert [row["title"] for row in rest["contracts"]] == [f"{token} {index:02d}" for index in range(4, -1, -1)]

            small = (await client.get(f"/v1/companies/{company}/contracts", params={"limit": 3, "offset": 3})).json()
            assert [row["title"] for row in small["contracts"]] == [f"{token} {index:02d}" for index in (26, 25, 24)]
            assert (await client.get(f"/v1/companies/{company}/contracts", params={"limit": 101})).status_code == 422
    finally:
        async with engine.begin() as conn:
            for table in (act_parties, act_identifiers):
                await conn.execute(table.delete().where(table.c.act_id.in_(acts)))
            await conn.execute(procurement_acts.delete().where(procurement_acts.c.id.in_(acts)))
            await conn.execute(entities.delete().where(entities.c.id == company))
            await conn.execute(sa.delete(source_records).where(source_records.c.id == source))
        await engine.dispose()
