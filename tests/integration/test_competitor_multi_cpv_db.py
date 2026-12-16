from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timezone

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api.main import app
from packages.domain.tables import (
    act_cpv_codes,
    act_parties,
    entities,
    procurement_acts,
    procurement_processes,
    source_records,
)


DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")

CPV_MATRIX = [
    "03000000", "09000000", "14000000", "15000000", "16000000",
    "18000000", "19000000", "22000000", "24000000", "30000000",
    "31000000", "32000000", "33000000", "34000000", "35000000",
    "37000000", "38000000", "39000000", "41000000", "42000000",
    "43000000", "44000000", "45000000", "48000000", "50000000",
    "51000000", "55000000", "60000000", "63000000", "64000000",
    "65000000", "66000000", "70000000", "71000000", "72000000",
    "73000000", "75000000", "76000000", "77000000", "79000000",
]


def _async_url() -> str:
    assert DATABASE_URL
    return DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)


async def test_competitor_discovery_joins_40_cpv_notices_to_dated_awards():
    source_id = uuid.uuid4()
    process_ids = [uuid.uuid4() for _ in CPV_MATRIX]
    notice_ids = [uuid.uuid4() for _ in CPV_MATRIX]
    award_ids = [uuid.uuid4() for _ in CPV_MATRIX]
    supplier_ids = [uuid.uuid4() for _ in CPV_MATRIX]
    token = f"cpvmatrix{uuid.uuid4().hex[:10]}"
    engine = create_async_engine(_async_url())

    try:
        async with engine.begin() as conn:
            await conn.execute(source_records.insert().values(
                id=source_id,
                source_system="TEST",
                resource_type="COMPETITOR_CPV_MATRIX",
                source_native_id=token,
                content_sha256=uuid.uuid4().hex * 2,
                payload_uri=f"test://{token}",
                fetched_at=datetime.now(timezone.utc),
                license_code="TEST",
                attribution_text="Competitor 40-CPV integration fixture",
                parse_status="PARSED",
            ))
            await conn.execute(entities.insert(), [
                {
                    "id": supplier_id,
                    "entity_type": "COMPANY",
                    "canonical_name": f"{token} supplier {index:02d}",
                    "normalized_name": f"{token.upper()} SUPPLIER {index:02d}",
                    "country_code": "GR",
                }
                for index, supplier_id in enumerate(supplier_ids)
            ])
            await conn.execute(procurement_processes.insert(), [
                {
                    "id": process_id,
                    "public_id": f"{token}-{index:02d}",
                    "title": f"{token} process {index:02d}",
                }
                for index, process_id in enumerate(process_ids)
            ])
            acts = []
            for index, process_id in enumerate(process_ids):
                acts.extend((
                    {
                        "id": notice_ids[index],
                        "process_id": process_id,
                        "act_type": "NOTICE",
                        "title": f"{token} notice {CPV_MATRIX[index]}",
                        "publication_date": date(2025, 12, 20),
                        "decision_date": None,
                        "amount_net": None,
                        "source_record_id": source_id,
                    },
                    {
                        "id": award_ids[index],
                        "process_id": process_id,
                        "act_type": "AWARD",
                        "title": f"{token} award {index:02d}",
                        "publication_date": None,
                        "decision_date": date(2026, 6, 15),
                        "amount_net": 10_000 + index,
                        "source_record_id": source_id,
                    },
                ))
            await conn.execute(procurement_acts.insert(), acts)
            await conn.execute(act_cpv_codes.insert(), [
                {
                    "act_id": notice_id,
                    "cpv_code": cpv,
                    "is_primary": True,
                    "source_record_id": source_id,
                }
                for notice_id, cpv in zip(notice_ids, CPV_MATRIX, strict=True)
            ])
            await conn.execute(act_parties.insert(), [
                {
                    "id": uuid.uuid4(),
                    "act_id": award_id,
                    "entity_id": supplier_id,
                    "party_role": "SUPPLIER",
                    "amount": 10_000 + index,
                    "source_record_id": source_id,
                }
                for index, (award_id, supplier_id) in enumerate(
                    zip(award_ids, supplier_ids, strict=True)
                )
            ])

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                "/v1/competitors/discover",
                params={
                    "cpv_prefixes": ",".join(CPV_MATRIX),
                    "keywords": token,
                    "taxonomy_match": "ALL",
                    "date_from": "2026-01-01",
                    "date_to": "2026-12-31",
                    "limit": 100,
                },
            )
        assert response.status_code == 200
        body = response.json()
        found_ids = {item["company_id"] for item in body["competitors"]}
        assert found_ids == {str(value) for value in supplier_ids}
        assert body["coverage"]["companies_found"] == 40
        assert body["coverage"]["processes_analyzed"] == 40
        assert body["scope"]["cpv_prefixes"] == CPV_MATRIX
        assert all(item["cpv_codes"] for item in body["competitors"])
    finally:
        async with engine.begin() as conn:
            await conn.execute(sa.delete(act_parties).where(act_parties.c.act_id.in_(award_ids)))
            await conn.execute(sa.delete(act_cpv_codes).where(act_cpv_codes.c.act_id.in_(notice_ids)))
            await conn.execute(sa.delete(procurement_acts).where(
                procurement_acts.c.id.in_([*notice_ids, *award_ids])
            ))
            await conn.execute(sa.delete(procurement_processes).where(
                procurement_processes.c.id.in_(process_ids)
            ))
            await conn.execute(sa.delete(entities).where(entities.c.id.in_(supplier_ids)))
            await conn.execute(sa.delete(source_records).where(source_records.c.id == source_id))
        await engine.dispose()
