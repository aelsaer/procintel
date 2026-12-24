"""A buyer's published staff come a page at a time, the ones the workspace follows first.

The largest buyer has 4,861 people on record; the page asked for all of them at once and
waited minutes (one query per person)."""

from __future__ import annotations

import os
import uuid

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api.main import app
from packages.domain.tables import decision_maker_watches, decision_makers, entities

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


async def test_buyer_staff_are_paged_with_followed_people_first(monkeypatch) -> None:
    engine = create_async_engine((DATABASE_URL or "").replace("postgresql://", "postgresql+asyncpg://", 1))
    token = f"staff{uuid.uuid4().hex[:8]}"
    tenant, buyer = uuid.uuid4(), uuid.uuid4()
    people = [uuid.uuid4() for _ in range(15)]
    monkeypatch.setenv("PROCINTEL_DEV_AUTH", "true")
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(tenant))
    monkeypatch.setenv("PROCINTEL_DEV_EMAIL", f"{token}@example.test")
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("INSERT INTO tenants (id, name, plan) VALUES (:id, :name, 'PROFESSIONAL')"),
                               {"id": tenant, "name": token})
            await conn.execute(entities.insert().values(
                id=buyer, entity_type="PUBLIC_BODY", canonical_name=f"Φορέας {token}", normalized_name=f"φορεας {token}",
            ))
            # Confidence falls with the index, so the last person comes last unless followed.
            await conn.execute(decision_makers.insert(), [
                {"id": person, "buyer_entity_id": buyer, "full_name": f"Πρόσωπο {index:02d} {token}",
                 "source_system": "TEST", "confidence": round(0.99 - index * 0.01, 2)}
                for index, person in enumerate(people)
            ])

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            followed = await client.post(f"/v1/decision-makers/{people[-1]}/watch", json={})
            assert followed.status_code in (200, 201), followed.text

            first = (await client.get(f"/v1/buyers/{buyer}/decision-makers")).json()
            assert first["total"] == 15 and first["limit"] == 12 and first["offset"] == 0
            ids = [person["id"] for person in first["stakeholders"]]
            assert ids[0] == str(people[-1]) and first["stakeholders"][0]["watched"]
            assert ids[1:] == [str(person) for person in people[:11]]

            rest = (await client.get(f"/v1/buyers/{buyer}/decision-makers", params={"offset": 12})).json()
            assert [person["id"] for person in rest["stakeholders"]] == [str(person) for person in people[11:14]]
            assert (await client.get(f"/v1/buyers/{buyer}/decision-makers", params={"limit": 101})).status_code == 422
    finally:
        async with engine.begin() as conn:
            await conn.execute(decision_maker_watches.delete().where(decision_maker_watches.c.tenant_id == tenant))
            await conn.execute(decision_makers.delete().where(decision_makers.c.buyer_entity_id == buyer))
            await conn.execute(entities.delete().where(entities.c.id == buyer))
        await engine.dispose()
