"""What is coming next: last year's contracts in the field that may be signed again."""

from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api.main import app
from packages.domain.tables import (
    act_cpv_codes,
    act_locations,
    act_parties,
    entities,
    procurement_acts,
    procurement_processes,
    source_records,
)
from services.analytics.coming_up import coming_up_for_tenant

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")

CALIBRATION = {"kinds": {
    "SERVICES/YEAR": {"contracts": 7780, "year_pct": 44.1, "before_pct": 20.6, "half_pct": 16.9,
                      "same_supplier_pct_of_year": 65.2},
    "SUPPLIES/YEAR": {"contracts": 6203, "year_pct": 51.4, "before_pct": 47.7, "half_pct": 43.3,
                      "same_supplier_pct_of_year": 32.9},
}}


async def test_coming_up_lists_yearly_services_in_the_field_not_yet_signed_again(monkeypatch) -> None:
    engine = create_async_engine((DATABASE_URL or "").replace("postgresql://", "postgresql+asyncpg://", 1))
    tenant, source, buyer, supplier = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    token = uuid.uuid4().hex[:10]
    today = datetime.now(timezone.utc).date()
    year_ago = today - timedelta(days=360)
    monkeypatch.setenv("PROCINTEL_DEV_AUTH", "true")
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(tenant))
    monkeypatch.setenv("PROCINTEL_DEV_EMAIL", f"{token}@example.test")

    names = ("due", "two years", "supply", "other field", "elsewhere", "signed again", "announced")
    processes = {name: uuid.uuid4() for name in (*names, "renewal", "new notice")}

    def contract(name: str, *, signed: date = year_ago, days: int = 365, kind: str = "Υπηρεσίες",
                 amount: str = "20000") -> dict:
        return {
            "id": uuid.uuid4(), "process_id": processes[name], "act_type": "CONTRACT", "title": f"{token} {name}",
            "submission_date": signed, "end_date": signed + timedelta(days=days), "amount_net": Decimal(amount),
            "source_details": {"contract_type": kind}, "source_record_id": source,
        }

    acts = {
        "due": contract("due"),
        "two years": contract("two years", days=730),
        "supply": contract("supply", kind="Προμήθειες"),
        "other field": contract("other field"),
        "elsewhere": contract("elsewhere"),
        "signed again": contract("signed again"),
        "renewal": contract("renewal", signed=today - timedelta(days=40), amount="22000"),
        "announced": contract("announced"),
        "new notice": {
            "id": uuid.uuid4(), "process_id": processes["new notice"], "act_type": "NOTICE",
            "title": f"{token} new notice", "publication_date": today - timedelta(days=10),
            "source_record_id": source,
        },
    }
    # "signed again" and "renewal" share a buyer and class; everything else has a buyer of its own,
    # except "announced", whose buyer has just published "new notice".
    buyers = {name: uuid.uuid4() for name in acts}
    buyers["renewal"] = buyers["signed again"]
    buyers["new notice"] = buyers["announced"]
    buyers["due"] = buyer
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("INSERT INTO tenants (id, name, plan) VALUES (:id, :name, 'PROFESSIONAL')"),
                               {"id": tenant, "name": token})
            await conn.execute(sa.text(
                """
                INSERT INTO business_profiles (id, tenant_id, company_name, cpv_prefixes, keywords, nuts_codes,
                                               classification_version)
                VALUES (gen_random_uuid(), :tenant, :name, ARRAY['77310000'], ARRAY[]::text[], ARRAY['EL30'], 1)
                """), {"tenant": tenant, "name": token})
            await conn.execute(source_records.insert().values(
                id=source, source_system="KHMDHS", resource_type="COMING_UP", source_native_id=token,
                content_sha256=uuid.uuid4().hex * 2, payload_uri=f"test://{token}",
                fetched_at=datetime.now(timezone.utc), license_code="TEST", attribution_text="Coming-up fixture",
                parse_status="PARSED",
            ))
            await conn.execute(entities.insert(), [
                *({"id": entity_id, "entity_type": "PUBLIC_BODY", "canonical_name": f"ΦΟΡΕΑΣ {name} {token}",
                   "normalized_name": f"φορεας {token} {index}"}
                  for index, (name, entity_id) in enumerate(buyers.items()) if name not in ("renewal", "new notice")),
                {"id": supplier, "entity_type": "COMPANY", "canonical_name": f"ΑΝΑΔΟΧΟΣ {token}",
                 "normalized_name": f"αναδοχος {token}"},
            ])
            await conn.execute(procurement_processes.insert(), [
                {"id": process_id, "public_id": f"{token}-{index}", "title": f"{token} {name}"}
                for index, (name, process_id) in enumerate(processes.items())
            ])
            await conn.execute(procurement_acts.insert(), [row for row in acts.values() if row["act_type"] == "CONTRACT"])
            await conn.execute(procurement_acts.insert(), [row for row in acts.values() if row["act_type"] == "NOTICE"])
            await conn.execute(act_parties.insert(), [
                *({"id": uuid.uuid4(), "act_id": row["id"], "entity_id": buyers[name], "party_role": "BUYER"}
                  for name, row in acts.items()),
                *({"id": uuid.uuid4(), "act_id": row["id"], "entity_id": supplier, "party_role": "SUPPLIER"}
                  for row in acts.values() if row["act_type"] == "CONTRACT"),
            ])
            await conn.execute(act_cpv_codes.insert(), [
                {"act_id": row["id"], "cpv_code": "30200000-1" if name == "other field" else "77310000-6",
                 "is_primary": True}
                for name, row in acts.items()
            ])
            await conn.execute(act_locations.insert(), [
                {"id": uuid.uuid4(), "act_id": row["id"], "nuts_code": "EL52" if name == "elsewhere" else "EL303"}
                for name, row in acts.items()
            ])

        async with engine.connect() as conn:
            found = await coming_up_for_tenant(conn, tenant_id=tenant, today=today, calibration=CALIBRATION)
        titles = {item.title.removeprefix(f"{token} "): item for item in found if item.title.startswith(token)}
        assert set(titles) == {"due", "announced"}
        due = titles["due"]
        assert due.buyer_name == f"ΦΟΡΕΑΣ due {token}" and due.supplier_name == f"ΑΝΑΔΟΧΟΣ {token}"
        assert due.expected_from == year_ago + timedelta(days=335) and due.signed_again_pct == 44.1
        assert due.announced_process_id is None
        assert titles["announced"].announced_process_id == str(processes["new notice"])

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/v1/intelligence/coming-up")
            assert response.status_code == 200, response.text
            rows = {row["title"].removeprefix(f"{token} ") for row in response.json()
                    if row["title"].startswith(token)}
            assert rows == {"due", "announced"}
    finally:
        async with engine.begin() as conn:
            act_ids = [row["id"] for row in acts.values()]
            await conn.execute(act_locations.delete().where(act_locations.c.act_id.in_(act_ids)))
            await conn.execute(act_cpv_codes.delete().where(act_cpv_codes.c.act_id.in_(act_ids)))
            await conn.execute(act_parties.delete().where(act_parties.c.act_id.in_(act_ids)))
            await conn.execute(procurement_acts.delete().where(procurement_acts.c.id.in_(act_ids)))
            await conn.execute(procurement_processes.delete().where(
                procurement_processes.c.id.in_(list(processes.values()))))
            await conn.execute(entities.delete().where(entities.c.id.in_([*buyers.values(), supplier])))
            await conn.execute(source_records.delete().where(source_records.c.id == source))
        await engine.dispose()
