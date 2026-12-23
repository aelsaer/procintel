"""The cost of an offer and what a contract leaves, estimated per tender from
the tender's reading and the company's filed accounts, and corrected by the
profile."""

from __future__ import annotations

import os
import random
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
    company_financials,
    entities,
    entity_identifiers,
    procurement_acts,
    procurement_processes,
    source_records,
    tender_requirement_readings,
    tender_verdicts,
)
from services.ingestion.connectors.khmdhs.afm import valid_greek_afm
from services.product.tender_decision import load_tender_facts
from services.product.verdict import bid_economics

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


def valid_afm() -> str:
    while True:
        head = "".join(random.choice("0123456789") for _ in range(8))
        number = head + str(sum(int(d) * 2 ** (8 - i) for i, d in enumerate(head)) % 11 % 10)
        if valid_greek_afm(number):
            return number


async def test_cost_and_margin_are_estimated_per_tender_until_the_profile_states_them(monkeypatch) -> None:
    engine = create_async_engine((DATABASE_URL or "").replace("postgresql://", "postgresql+asyncpg://", 1))
    tenant, source, company, process, notice, small, request = (uuid.uuid4() for _ in range(7))
    token, afm = uuid.uuid4().hex[:10], valid_afm()
    now, today = datetime.now(timezone.utc), datetime.now(timezone.utc).date()
    monkeypatch.setenv("PROCINTEL_DEV_AUTH", "true")
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(tenant))
    monkeypatch.setenv("PROCINTEL_DEV_EMAIL", f"{token}@example.test")
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("INSERT INTO tenants (id, name, plan) VALUES (:id, :name, 'PROFESSIONAL')"),
                               {"id": tenant, "name": token})
            await conn.execute(sa.text(
                """
                INSERT INTO business_profiles (id, tenant_id, company_name, cpv_prefixes, keywords,
                                               classification_version, company_afm)
                VALUES (gen_random_uuid(), :tenant, :name, ARRAY['72'], ARRAY[]::text[], 1, :afm)
                """), {"tenant": tenant, "name": token, "afm": afm})
            await conn.execute(source_records.insert().values(
                id=source, source_system="KHMDHS", resource_type="NOTICE", source_native_id=token,
                content_sha256=uuid.uuid4().hex * 2, payload_uri=f"test://{token}", fetched_at=now,
                license_code="TEST", attribution_text="Bid cost fixture", parse_status="PARSED",
            ))
            await conn.execute(entities.insert().values(
                id=company, entity_type="COMPANY", canonical_name=f"ΔΟΚΙΜΗ {token} ΙΚΕ",
                normalized_name=f"δοκιμη {token} ικε",
            ))
            await conn.execute(entity_identifiers.insert().values(
                id=uuid.uuid4(), entity_id=company, scheme="AFM", value_raw=afm, value_normalized=afm,
                country_code="GR", confidence=1, identifier_valid=True, match_eligibility="ELIGIBLE",
            ))
            await conn.execute(company_financials.insert(), [
                # 2025: 300,000 before tax on 1,200,000 turnover and 300,000 other income: 20%.
                {"entity_id": company, "fiscal_year": 2025, "turnover": Decimal("1200000"),
                 "other_income": Decimal("300000"), "profit_before_tax": Decimal("300000"), "statement_year": 2025},
                {"entity_id": company, "fiscal_year": 2024, "turnover": Decimal("1000000"),
                 "other_income": Decimal("0"), "profit_before_tax": Decimal("50000"), "statement_year": 2025},
            ])
            await conn.execute(procurement_processes.insert().values(
                id=process, public_id=f"cost-{token}", title=f"Ψηφιακή πλατφόρμα {token}",
            ))
            await conn.execute(procurement_acts.insert().values(
                id=notice, process_id=process, act_type="NOTICE", title=f"Ψηφιακή πλατφόρμα {token}",
                publication_date=today, submission_deadline=now + timedelta(days=30), amount_net=Decimal("400000"),
                procedure_type="Ανοικτή διαδικασία", source_record_id=source,
            ))
            await conn.execute(act_cpv_codes.insert().values(act_id=notice, cpv_code="72000000"))
            # A 3,000 € request, not announced: a direct award is the rule at that amount.
            await conn.execute(procurement_processes.insert().values(
                id=small, public_id=f"cost-small-{token}", title=f"Συντήρηση ιστοσελίδας {token}",
            ))
            await conn.execute(procurement_acts.insert().values(
                id=request, process_id=small, act_type="REQUEST", title=f"Συντήρηση ιστοσελίδας {token}",
                publication_date=today, submission_date=today, amount_net=Decimal("3000"), source_record_id=source,
            ))
            await conn.execute(act_cpv_codes.insert().values(act_id=request, cpv_code="72000000"))
            await conn.execute(tender_requirement_readings.insert().values(
                tenant_id=tenant, process_id=process, status="READ", pages_total=200, pages_read=30,
                result={
                    "requirements": [{"kind": "OTHER", "requirement": f"όρος {n}"} for n in range(10)],
                    "participation_guarantee": "2% της εκτιμώμενης αξίας χωρίς ΦΠΑ, ήτοι 8.000,00 €",
                },
            ))

        async with engine.connect() as conn:
            facts = await load_tender_facts(
                conn, process_id=process, tenant_id=tenant, title=f"Ψηφιακή πλατφόρμα {token}", budget=None,
                deadline=now + timedelta(days=30), requirements=[],
            )
        cost, margin = facts.cost_estimate, facts.margin_estimate
        # Open procedure 3 days + 4 for 400,000 € + 2 for 200 pages + 1 for 10 terms = 10 days.
        assert cost is not None and cost.documents_read
        assert cost.days == pytest.approx(10.0)
        assert cost.guarantee_fee == pytest.approx(8000 * 0.02 * 9 / 12 + 50)
        assert cost.amount == pytest.approx(10 * 160 + 170)
        assert margin is not None and (margin.fiscal_year, margin.pct) == (2025, pytest.approx(20.0))
        economics = bid_economics(facts, None)
        assert economics is not None and economics.estimated
        assert economics.profit == pytest.approx(400000 * 0.20)

        # The small request is costed as a direct award (half a day), not as
        # an unknown procedure (three days), so it is not "not worth it".
        async with engine.connect() as conn:
            facts = await load_tender_facts(
                conn, process_id=small, tenant_id=tenant, title=f"Συντήρηση ιστοσελίδας {token}", budget=None,
                deadline=None, requirements=[],
            )
        assert facts.direct_award is not None
        assert facts.cost_estimate.days == pytest.approx(0.5 + 3000 / 100000)
        economics = bid_economics(facts, None)
        assert economics.profit > facts.cost_estimate.amount

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            verdict = (await client.get(f"/v1/bid-reports/{process}/verdict")).json()
            worth = next(answer for answer in verdict["answers"] if answer["key"] == "worth")
            assert "Εκτίμηση για αυτόν τον διαγωνισμό" in worth["answer"]
            assert "10 ημέρες εργασίας" in worth["answer"] and "εγγυητική" in worth["answer"]
            assert "το 2025, από τον ισολογισμό στο ΓΕΜΗ" in worth["answer"]

            profile = (await client.get("/v1/business-profile")).json()
            assert profile["estimated_margin_year"] == 2025
            assert profile["estimated_margin_pct"] == pytest.approx(20.0)
            assert profile["default_day_rate"] == 160

            body = {"description": "", "cpv_prefixes": ["72"], "classify": False, "bid_day_rate": 250}
            saved = await client.put("/v1/business-profile", json=body)
            assert saved.status_code == 200, saved.text
            assert Decimal(str(saved.json()["bid_day_rate"])) == 250
            async with engine.connect() as conn:
                facts = await load_tender_facts(
                    conn, process_id=process, tenant_id=tenant, title=None, budget=None,
                    deadline=now + timedelta(days=30), requirements=[],
                )
            assert facts.cost_estimate.amount == pytest.approx(10 * 250 + 170)

            # Stated in the profile, nothing is estimated; left out of a save, they stay.
            saved = await client.put("/v1/business-profile", json={**body, "bid_cost": 900, "margin_pct": 12})
            assert saved.status_code == 200, saved.text
            saved = await client.put("/v1/business-profile", json={"description": "", "cpv_prefixes": ["72"],
                                                                     "classify": False})
            assert Decimal(str(saved.json()["bid_cost"])) == 900
            verdict = (await client.get(f"/v1/bid-reports/{process}/verdict")).json()
            worth = next(answer for answer in verdict["answers"] if answer["key"] == "worth")
            assert "Εκτίμηση" not in worth["answer"]
            assert "900 €" in worth["answer"]
    finally:
        async with engine.begin() as conn:
            await conn.execute(sa.delete(tender_verdicts).where(tender_verdicts.c.tenant_id == tenant))
            await conn.execute(sa.delete(tender_requirement_readings).where(
                tender_requirement_readings.c.tenant_id == tenant))
            await conn.execute(sa.text("DELETE FROM opportunity_scores WHERE tenant_id = :t"), {"t": tenant})
            await conn.execute(sa.text("DELETE FROM opportunity_score_jobs WHERE tenant_id = :t"), {"t": tenant})
            await conn.execute(sa.delete(act_cpv_codes).where(act_cpv_codes.c.act_id.in_([notice, request])))
            await conn.execute(sa.delete(procurement_acts).where(procurement_acts.c.id.in_([notice, request])))
            await conn.execute(sa.delete(procurement_processes).where(procurement_processes.c.id.in_([process, small])))
            await conn.execute(sa.delete(company_financials).where(company_financials.c.entity_id == company))
            await conn.execute(sa.delete(entity_identifiers).where(entity_identifiers.c.entity_id == company))
            await conn.execute(sa.delete(entities).where(entities.c.id == company))
            await conn.execute(sa.delete(source_records).where(source_records.c.id == source))
        await engine.dispose()
