"""Competitor discovery and profile against the workspace's own company:
shared buyers and head-to-head counts, inside and outside the period."""

from __future__ import annotations

import os
import random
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
    entity_identifiers,
    procurement_acts,
    procurement_processes,
    process_participations,
    source_records,
)
from services.competitors.participation import record_participation

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


async def test_shared_buyers_and_head_to_head_with_the_reference_company():
    token = f"refcomp{uuid.uuid4().hex[:10]}"
    afm = f"{random.randrange(10**8, 10**9)}"
    source_id = uuid.uuid4()
    near, far, reference, rival = (uuid.uuid4() for _ in range(4))
    processes: list[uuid.UUID] = []
    acts: list[uuid.UUID] = []
    engine = create_async_engine(DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1))

    async def award(conn, buyer: uuid.UUID, day: date, suppliers: tuple[uuid.UUID, ...]) -> uuid.UUID:
        process_id, act_id = uuid.uuid4(), uuid.uuid4()
        await conn.execute(procurement_processes.insert().values(
            id=process_id, public_id=f"{token}-{process_id}", title=f"{token} λογισμικό", buyer_entity_id=buyer,
        ))
        await conn.execute(procurement_acts.insert().values(
            id=act_id, process_id=process_id, act_type="AWARD", title=f"{token} λογισμικό", decision_date=day,
            amount_net=20_000, source_record_id=source_id,
        ))
        await conn.execute(act_cpv_codes.insert().values(
            act_id=act_id, cpv_code="72212000", is_primary=True, source_record_id=source_id,
        ))
        for supplier in suppliers:
            await conn.execute(act_parties.insert().values(
                id=uuid.uuid4(), act_id=act_id, entity_id=supplier, party_role="SUPPLIER", amount=20_000,
                source_record_id=source_id,
            ))
        processes.append(process_id)
        acts.append(act_id)
        return process_id

    try:
        async with engine.begin() as conn:
            await conn.execute(source_records.insert().values(
                id=source_id, source_system="TEST", resource_type="COMPETITOR_REFERENCE", source_native_id=token,
                content_sha256=uuid.uuid4().hex * 2, payload_uri=f"test://{token}",
                fetched_at=datetime.now(timezone.utc), parse_status="PARSED",
            ))
            await conn.execute(entities.insert(), [
                {"id": near, "entity_type": "PUBLIC_BODY", "canonical_name": f"{token} Δήμος Α",
                 "normalized_name": f"{token} δημος α"},
                {"id": far, "entity_type": "PUBLIC_BODY", "canonical_name": f"{token} Δήμος Β",
                 "normalized_name": f"{token} δημος β"},
                {"id": reference, "entity_type": "COMPANY", "canonical_name": f"{token} Εμείς ΑΕ",
                 "normalized_name": f"{token} εμεις αε"},
                {"id": rival, "entity_type": "COMPANY", "canonical_name": f"{token} Αντίπαλος ΑΕ",
                 "normalized_name": f"{token} αντιπαλος αε"},
            ])
            await conn.execute(entity_identifiers.insert().values(
                id=uuid.uuid4(), entity_id=reference, scheme="AFM", value_raw=afm, value_normalized=afm,
            ))
            # Both won parts of one tender; the rival won another where we only bid;
            # and long ago it won elsewhere.
            await award(conn, near, date(2026, 6, 1), (reference, rival))
            bid_only = await award(conn, near, date(2026, 7, 1), (rival,))
            await award(conn, far, date(2024, 3, 1), (rival,))
            await record_participation(conn, process_id=bid_only, role="BIDDER", evidence_type="OFFICIAL_SOURCE",
                                       confidence=1.0, entity_id=reference, participant_name=f"{token} Εμείς ΑΕ")

        scope = {"cpv_prefixes": "72", "keywords": token, "taxonomy_match": "ALL", "reference_afm": afm}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            period = await client.get("/v1/competitors/discover",
                                      params={**scope, "date_from": "2026-01-01", "date_to": "2026-12-31"})
            history = await client.get("/v1/competitors/discover", params=scope)
            profile = await client.get(f"/v1/competitors/{rival}", params={"reference_afm": afm})

        assert period.status_code == 200, period.text
        found = {item["company_id"]: item for item in period.json()["competitors"]}
        assert set(found) == {str(rival)}  # never the workspace's own company
        assert (found[str(rival)]["award_count"], found[str(rival)]["buyer_count"]) == (2, 1)
        assert (found[str(rival)]["shared_buyer_count"], found[str(rival)]["head_to_head_count"]) == (1, 2)

        assert history.status_code == 200, history.text
        everything = {item["company_id"]: item for item in history.json()["competitors"]}
        assert (everything[str(rival)]["award_count"], everything[str(rival)]["buyer_count"]) == (3, 2)
        assert everything[str(rival)]["shared_buyer_count"] == 1

        assert profile.status_code == 200, profile.text
        assert profile.json()["metrics"]["head_to_head_count"] == 2
    finally:
        async with engine.begin() as conn:
            await conn.execute(process_participations.delete().where(process_participations.c.process_id.in_(processes)))
            for table in (act_parties, act_cpv_codes):
                await conn.execute(table.delete().where(table.c.act_id.in_(acts)))
            await conn.execute(procurement_acts.delete().where(procurement_acts.c.id.in_(acts)))
            await conn.execute(procurement_processes.delete().where(procurement_processes.c.id.in_(processes)))
            await conn.execute(entity_identifiers.delete().where(entity_identifiers.c.entity_id == reference))
            await conn.execute(entities.delete().where(entities.c.id.in_([near, far, reference, rival])))
            await conn.execute(sa.delete(source_records).where(source_records.c.id == source_id))
        await engine.dispose()
