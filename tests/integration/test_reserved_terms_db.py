"""A stored reading with a term reserved to one company: the verdict says
"probably not" and the reading shows who the term is for."""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api.main import app
from packages.domain.tables import (
    act_cpv_codes,
    procurement_acts,
    procurement_processes,
    source_records,
    tender_requirement_readings,
    tender_verdicts,
)

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


async def test_a_reserved_term_makes_the_verdict_a_probably_not(monkeypatch) -> None:
    engine = create_async_engine((DATABASE_URL or "").replace("postgresql://", "postgresql+asyncpg://", 1))
    tenant, source, process, notice = (uuid.uuid4() for _ in range(4))
    token = uuid.uuid4().hex[:10]
    now = datetime.now(timezone.utc)
    monkeypatch.setenv("PROCINTEL_DEV_AUTH", "true")
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(tenant))
    monkeypatch.setenv("PROCINTEL_DEV_EMAIL", f"{token}@example.test")
    term = {
        "kind": "OTHER", "requirement_type": "ELIGIBILITY", "requirement": "Κάτοχος των δικαιωμάτων του ΔΗΜΟΣ-ERP",
        "threshold": None, "document_id": None, "document_title": "Διακήρυξη", "page_number": 12,
        "quote": "ο κάτοχος των πνευματικών δικαιωμάτων του λογισμικού ΔΗΜΟΣ-ERP", "quote_found": "EXACT",
        "company_status": "UNKNOWN", "company_reason": "Επιβεβαιώστε.", "reserved_to": "ΔΗΜΟΣ-ERP",
    }
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("INSERT INTO tenants (id, name, plan) VALUES (:id, :name, 'PROFESSIONAL')"),
                               {"id": tenant, "name": token})
            await conn.execute(sa.text(
                """
                INSERT INTO business_profiles (id, tenant_id, company_name, cpv_prefixes, keywords, classification_version)
                VALUES (gen_random_uuid(), :tenant, :name, ARRAY['72'], ARRAY[]::text[], 1)
                """), {"tenant": tenant, "name": token})
            await conn.execute(source_records.insert().values(
                id=source, source_system="KHMDHS", resource_type="notice", source_native_id=token,
                content_sha256=uuid.uuid4().hex * 2, payload_uri=f"test://{token}", fetched_at=now,
                license_code="TEST", attribution_text="Reserved fixture", parse_status="PARSED",
            ))
            await conn.execute(procurement_processes.insert().values(
                id=process, public_id=f"reserved-{token}", title=f"Αναβάθμιση ERP {token}",
            ))
            await conn.execute(procurement_acts.insert().values(
                id=notice, process_id=process, act_type="NOTICE", title=f"Αναβάθμιση ERP {token}",
                publication_date=datetime.now(timezone.utc).date(), submission_deadline=now + timedelta(days=20),
                amount_net=Decimal("80000"), procedure_type="Ανοικτή διαδικασία", source_record_id=source,
            ))
            await conn.execute(act_cpv_codes.insert().values(act_id=notice, cpv_code="72260000"))
            await conn.execute(tender_requirement_readings.insert().values(
                tenant_id=tenant, process_id=process, status="READ", pages_total=40, pages_read=12,
                finished_at=now, result={"requirements": [term], "participation_guarantee": None},
            ))

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            verdict = (await client.get(f"/v1/bid-reports/{process}/verdict")).json()
            assert (verdict["verdict"], verdict["decided_by"]) == ("SKIP", "RESERVED_TO_ONE")
            assert verdict["headline"].startswith("Μάλλον όχι: ένας όρος ταιριάζει μόνο σε «ΔΗΜΟΣ-ERP»")
            reading = await client.get(f"/v1/requirement-readings/{process}")
            assert reading.status_code == 200, reading.text
            assert reading.json()["requirements"][0]["reserved_to"] == "ΔΗΜΟΣ-ERP"

            # Once the owner marks the term as met (they hold the rights), nothing holds them back.
            async with engine.begin() as conn:
                await conn.execute(tender_requirement_readings.update().where(
                    tender_requirement_readings.c.process_id == process).values(
                    result={"requirements": [{**term, "company_status": "MET"}]}))
            verdict = (await client.get(f"/v1/bid-reports/{process}/verdict")).json()
            assert verdict["decided_by"] != "RESERVED_TO_ONE"
    finally:
        async with engine.begin() as conn:
            await conn.execute(sa.delete(tender_verdicts).where(tender_verdicts.c.tenant_id == tenant))
            await conn.execute(sa.delete(tender_requirement_readings).where(
                tender_requirement_readings.c.tenant_id == tenant))
            await conn.execute(sa.delete(act_cpv_codes).where(act_cpv_codes.c.act_id == notice))
            await conn.execute(sa.delete(procurement_acts).where(procurement_acts.c.id == notice))
            await conn.execute(sa.delete(procurement_processes).where(procurement_processes.c.id == process))
            await conn.execute(sa.delete(source_records).where(source_records.c.id == source))
        await engine.dispose()
