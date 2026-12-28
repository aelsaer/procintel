"""Bid or skip, from the API down to the rows it reads."""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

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
    opportunity_scores,
    procurement_acts,
    procurement_processes,
    source_records,
    tender_verdicts,
)
from services.product.tender_decision import refresh_verdicts

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


async def test_verdict_endpoint_reads_profile_deadlines_and_awards(monkeypatch) -> None:
    engine = create_async_engine((DATABASE_URL or "").replace("postgresql://", "postgresql+asyncpg://", 1))
    tenant, source, winner = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    token = uuid.uuid4().hex[:10]
    now, today = datetime.now(timezone.utc), datetime.now(timezone.utc).date()
    names = ("ours", "other field", "awarded", "corrected", "unclear")
    processes = {name: uuid.uuid4() for name in names}
    monkeypatch.setenv("PROCINTEL_DEV_AUTH", "true")
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(tenant))
    monkeypatch.setenv("PROCINTEL_DEV_EMAIL", f"{token}@example.test")

    def act(process: str, kind: str = "NOTICE", **values) -> dict:
        return {
            "id": uuid.uuid4(), "process_id": processes[process], "act_type": kind, "title": f"{token} {process}",
            "publication_date": today, "submission_deadline": None, "decision_date": None,
            "source_record_id": source, "amount_net": None, "amount_gross": None, **values,
        }

    far, past = now + timedelta(days=25), now - timedelta(days=5)
    acts = {
        "ours": act("ours", submission_deadline=far),
        "other field": act("other field", submission_deadline=far),
        "awarded notice": act("awarded", submission_deadline=far, amount_net=10000, amount_gross=12400),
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
            assert [answer["key"] for answer in found["ours"]["answers"]] == [
                "can_bid", "can_win", "price", "buyer", "rivals", "worth", "changed"]

            report = await client.get(f"/v1/bid-reports/{processes['awarded']}")
            assert report.status_code == 200, report.text
            assert report.json()["verdict"]["verdict"] == "SKIP"
            assert report.json()["recommendation"] == "NO_BID"
            # The report's heading shows the budget before VAT, as the tender page does.
            assert float(report.json()["budget_net"]) == 10000 and float(report.json()["budget"]) == 12400
            pdf = await client.get(f"/v1/bid-reports/{processes['ours']}/pdf")
            assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")
            assert (await client.get(f"/v1/bid-reports/{uuid.uuid4()}/verdict")).status_code == 404

            # The list shows the stored verdicts, tenders to skip last.
            async with engine.begin() as conn:
                await conn.execute(opportunity_scores.insert(), [
                    {
                        "id": uuid.uuid4(), "tenant_id": tenant, "process_id": processes[name], "profile_version": 1,
                        "total_score": score, "cpv_company_fit_score": 1, "buyer_affinity_score": 1, "timing_score": 1,
                        "competitive_attractiveness_score": 1, "contract_value_fit_score": 1,
                        "data_confidence_score": 1, "evidence": [],
                    }
                    for name, score in (("other field", 90), ("ours", 40))
                ])
            async with engine.connect() as conn:
                assert await refresh_verdicts(conn, tenant) == 2
                assert await refresh_verdicts(conn, tenant) == 2  # replaces, never piles up
            rows = (await client.get("/v1/intelligence/opportunities")).json()
            assert [(row["process_id"], row["verdict"]) for row in rows] == [
                (str(processes["ours"]), "CONSIDER"), (str(processes["other field"]), "SKIP"),
            ]
            assert rows[0]["verdict_headline"] == found["ours"]["headline"]

            # A Go stored days ago turns to "think about it" once fewer than
            # five days are left, as the tender page says, without a rescore.
            soon = now + timedelta(days=2)
            acts["uncorrected"]=act("ours",submission_deadline=now+timedelta(days=10),publication_date=today-timedelta(days=1))
            async with engine.begin() as conn:
                await conn.execute(procurement_acts.insert().values(**acts["uncorrected"]))
                await conn.execute(sa.update(tender_verdicts).where(
                    tender_verdicts.c.tenant_id == tenant, tender_verdicts.c.process_id == processes["ours"],
                ).values(verdict="GO", headline="Αξίζει να το δείτε."))
                await conn.execute(sa.update(procurement_acts).where(
                    procurement_acts.c.id == acts["ours"]["id"]).values(submission_deadline=soon))
            rows = (await client.get("/v1/intelligence/opportunities")).json()
            ours = next(row for row in rows if row["process_id"] == str(processes["ours"]))
            assert ours["verdict"] == "CONSIDER"
            assert ours["verdict_headline"].startswith("Λίγος χρόνος για την προσφορά")
            page = (await client.get(f"/v1/bid-reports/{processes['ours']}/verdict")).json()
            assert page["verdict"] == "CONSIDER"
            from services.assistant.queries import open_tenders
            async with engine.begin() as conn:
                query=await open_tenders(conn,tenant_id=tenant,scope=None,within_days=3,verdict="CONSIDER")
                assert any(r["process_id"]==str(processes["ours"]) for r in query["rows"])
                assert not (await open_tenders(conn,tenant_id=tenant,scope=None,within_days=None,verdict="GO"))["rows"]
    finally:
        async with engine.begin() as conn:
            ids = [row["id"] for row in acts.values()]
            for table in (tender_verdicts, opportunity_scores):
                await conn.execute(sa.delete(table).where(table.c.tenant_id == tenant))
            for table in (act_parties, act_cpv_codes, act_identifiers):
                await conn.execute(sa.delete(table).where(table.c.act_id.in_(ids)))
            await conn.execute(sa.delete(procurement_acts).where(procurement_acts.c.id.in_(ids)))
            await conn.execute(sa.delete(procurement_processes).where(
                procurement_processes.c.id.in_(list(processes.values()))))
            await conn.execute(sa.delete(entities).where(entities.c.id == winner))
            await conn.execute(sa.delete(source_records).where(source_records.c.id == source))
        await engine.dispose()
