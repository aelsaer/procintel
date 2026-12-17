"""Bid or skip, from the API down to the rows it reads."""

from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api.main import app
from packages.domain.tables import (
    act_cpv_codes,
    act_identifiers,
    act_parties,
    entities,
    procurement_acts,
    procurement_processes,
    source_records,
)

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


async def test_verdict_endpoint_reads_profile_deadlines_and_awards(monkeypatch) -> None:
    engine = create_async_engine((DATABASE_URL or "").replace("postgresql://", "postgresql+asyncpg://", 1))
    tenant, source, winner = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    token = uuid.uuid4().hex[:10]
    now, today = datetime.now(timezone.utc), date.today()
    names = ("ours", "other field", "awarded", "corrected", "unclear")
    processes = {name: uuid.uuid4() for name in names}
    monkeypatch.setenv("PROCINTEL_DEV_AUTH", "true")
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(tenant))
    monkeypatch.setenv("PROCINTEL_DEV_EMAIL", f"{token}@example.test")

    def act(process: str, kind: str = "NOTICE", **values) -> dict:
        return {
            "id": uuid.uuid4(), "process_id": processes[process], "act_type": kind, "title": f"{token} {process}",
            "publication_date": today, "submission_deadline": None, "decision_date": None,
            "source_record_id": source, **values,
        }

    far, past = now + timedelta(days=25), now - timedelta(days=5)
    acts = {
        "ours": act("ours", submission_deadline=far),
        "other field": act("other field", submission_deadline=far),
        "awarded notice": act("awarded", submission_deadline=far),
        "award": act("awarded", "AWARD", decision_date=today),
        # Same day, same tender: the later ΑΔΑΜ corrects a deadline typo.
        "typo": act("corrected", submission_deadline=past),
        "correction": act("corrected", submission_deadline=far),
        "older, open": act("unclear", submission_deadline=far, publication_date=today - timedelta(days=9)),
        "newer, expired": act("unclear", submission_deadline=past),
    }
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("INSERT INTO tenants (id, name, plan) VALUES (:id, :name, 'PROFESSIONAL')"),
                               {"id": tenant, "name": token})
            await conn.execute(sa.text(
                """
                INSERT INTO business_profiles (id, tenant_id, company_name, cpv_prefixes, keywords, classification_version)
                VALUES (gen_random_uuid(), :tenant, :name, ARRAY['7731'], ARRAY[]::text[], 1)
                """), {"tenant": tenant, "name": token})
            await conn.execute(source_records.insert().values(
                id=source, source_system="KHMDHS", resource_type="VERDICT", source_native_id=token,
                content_sha256=uuid.uuid4().hex * 2, payload_uri=f"test://{token}", fetched_at=now,
                license_code="TEST", attribution_text="Verdict fixture", parse_status="PARSED",
            ))
            await conn.execute(entities.insert().values(
                id=winner, entity_type="COMPANY", canonical_name=f"ΑΛΦΑ,,{token}", normalized_name=f"αλφα {token}",
            ))
            await conn.execute(procurement_processes.insert(), [
                {"id": process_id, "public_id": f"{token}-{index}", "title": f"{token} {name}"}
                for index, (name, process_id) in enumerate(processes.items())
            ])
            await conn.execute(procurement_acts.insert(), list(acts.values()))
            await conn.execute(act_parties.insert().values(
                id=uuid.uuid4(), act_id=acts["award"]["id"], entity_id=winner, party_role="SUPPLIER",
            ))
            await conn.execute(act_cpv_codes.insert(), [
                {"act_id": row["id"], "cpv_code": "30200000" if name == "other field" else "77310000"}
                for name, row in acts.items()
            ])
            await conn.execute(act_identifiers.insert(), [
                {"id": uuid.uuid4(), "act_id": acts[name]["id"], "scheme": "ADAM", "value_raw": adam, "value_normalized": adam}
                for name, adam in (("typo", f"26PROC1{token}"), ("correction", f"26PROC2{token}"))
            ])

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            found = {}
            for name, process_id in processes.items():
                response = await client.get(f"/v1/bid-reports/{process_id}/verdict")
                assert response.status_code == 200, response.text
                found[name] = response.json()
            assert {name: row["decided_by"] for name, row in found.items()} == {
                "ours": "NO_HISTORY",
                "other field": "OUT_OF_FIELD",
                "awarded": "ALREADY_AWARDED",
                "corrected": "NO_HISTORY",
                "unclear": "DEADLINE_UNCLEAR",
            }
            assert found["ours"]["verdict"] == "CONSIDER"
            assert f"ΑΛΦΑ {token}" in found["awarded"]["headline"]
            assert len(found["ours"]["answers"]) == 5

            report = await client.get(f"/v1/bid-reports/{processes['awarded']}")
            assert report.status_code == 200, report.text
            assert report.json()["verdict"]["verdict"] == "SKIP"
            assert report.json()["recommendation"] == "NO_BID"
            pdf = await client.get(f"/v1/bid-reports/{processes['ours']}/pdf")
            assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")
            assert (await client.get(f"/v1/bid-reports/{uuid.uuid4()}/verdict")).status_code == 404
    finally:
        async with engine.begin() as conn:
            ids = [row["id"] for row in acts.values()]
            for table in (act_parties, act_cpv_codes, act_identifiers):
                await conn.execute(sa.delete(table).where(table.c.act_id.in_(ids)))
            await conn.execute(sa.delete(procurement_acts).where(procurement_acts.c.id.in_(ids)))
            await conn.execute(sa.delete(procurement_processes).where(
                procurement_processes.c.id.in_(list(processes.values()))))
            await conn.execute(sa.delete(entities).where(entities.c.id == winner))
            await conn.execute(sa.delete(source_records).where(source_records.c.id == source))
        await engine.dispose()
