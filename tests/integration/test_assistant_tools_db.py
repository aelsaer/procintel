"""The assistant's tools for "what is open", "where" and finding one tender, on a
real database: open notices in a subject with their total, a tender found by
ΑΔΑΜ or by title words, tenders per region for the map, and a topic with no
searchable words sent back to the user."""

from __future__ import annotations

import datetime as dt
import os
import random
import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api import assistant_tools
from packages.domain.tables import (
    act_cpv_codes,
    act_identifiers,
    act_parties,
    entities,
    procurement_acts,
    procurement_processes,
    source_records,
)
from services.assistant import queries
from services.assistant.context import Context, PageFilters, ToolRefusal, Workspace, resolve_scope

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


async def test_open_tenders_regions_and_finding_a_tender():
    token = f"asstool{uuid.uuid4().hex[:8]}"
    code = f"99{random.randrange(10000, 99999)}7"
    regions = (f"ELZ{random.randrange(1, 9)}", f"ELY{random.randrange(1, 9)}")
    adam = f"26PROC{random.randrange(10**11, 10**12)}"
    # A word only the buyer's name holds, so a search with it must look at buyers.
    place = f"ορεινης{uuid.uuid4().hex[:6]}"
    source_id, buyer, winner = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    open_process, done_process = uuid.uuid4(), uuid.uuid4()
    acts: list[uuid.UUID] = []
    now = dt.datetime.now(dt.timezone.utc)
    engine = create_async_engine(DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1))

    async def act(conn, process_id, act_type, *, amount, deadline=None, places=(), supplier=None):
        act_id = uuid.uuid4()
        await conn.execute(procurement_acts.insert().values(
            id=act_id, process_id=process_id, act_type=act_type, title=f"Υπηρεσίες χαρτογράφησης {token}",
            publication_date=dt.date(2026, 3, 1), submission_date=dt.date(2026, 3, 1), amount_net=amount,
            submission_deadline=deadline, source_record_id=source_id,
        ))
        await conn.execute(act_cpv_codes.insert().values(act_id=act_id, cpv_code=code, is_primary=True,
                                                         source_record_id=source_id))
        for nuts in places:
            await conn.execute(sa.text(
                "INSERT INTO act_locations (id, act_id, nuts_code, location_kind, evidence) "
                "VALUES (:id, :act, :nuts, 'PERFORMANCE', '{}'::jsonb)"
            ), {"id": uuid.uuid4(), "act": act_id, "nuts": nuts})
        if supplier:
            await conn.execute(act_parties.insert().values(id=uuid.uuid4(), act_id=act_id, entity_id=supplier,
                                                           party_role="SUPPLIER", amount=amount,
                                                           source_record_id=source_id))
        acts.append(act_id)
        return act_id

    try:
        async with engine.begin() as conn:
            await conn.execute(source_records.insert().values(
                id=source_id, source_system="TEST", resource_type="ASSISTANT_TOOLS", source_native_id=token,
                content_sha256=uuid.uuid4().hex * 2, payload_uri=f"test://{token}", fetched_at=now,
                parse_status="PARSED",
            ))
            await conn.execute(sa.text(
                "INSERT INTO cpv_codes (code, prefix_2, prefix_3, prefix_4, prefix_5, description_el) "
                "VALUES (:code, LEFT(:code, 2), LEFT(:code, 3), LEFT(:code, 4), LEFT(:code, 5), :description)"
            ), {"code": code, "description": f"Υπηρεσίες χαρτογράφησης {token}"})
            for index, nuts in enumerate(regions):
                await conn.execute(sa.text(
                    "INSERT INTO nuts_areas (code, level, name_el, classification_version, geom) VALUES "
                    "(:code, 2, :name, 'TEST', ST_Multi(ST_Buffer(ST_SetSRID(ST_MakePoint(:lon, 38), 4326), 0.1)))"
                ), {"code": nuts, "name": f"Περιφέρεια {token} {index}", "lon": 21 + index})
            await conn.execute(entities.insert(), [
                {"id": buyer, "entity_type": "PUBLIC_ORGANIZATION", "canonical_name": f"{token} Περιφέρεια {place}",
                 "normalized_name": f"{token.upper()} ΠΕΡΙΦΕΡΕΙΑ {place.upper()}"},
                {"id": winner, "entity_type": "COMPANY", "canonical_name": f"{token} ΓΕΩ ΑΕ",
                 "normalized_name": f"{token.upper()} ΓΕΩ ΑΕ"},
            ])
            for process_id in (open_process, done_process):
                await conn.execute(procurement_processes.insert().values(
                    id=process_id, public_id=f"{token}-{process_id}", title=f"Υπηρεσίες χαρτογράφησης {token}",
                    buyer_entity_id=buyer,
                ))
            notice = await act(conn, open_process, "NOTICE", amount=50_000, deadline=now + dt.timedelta(days=10),
                               places=(regions[0],))
            await conn.execute(act_identifiers.insert().values(id=uuid.uuid4(), act_id=notice, scheme="ADAM",
                                                               value_raw=adam, value_normalized=adam, confidence=1))
            # Done: its notice closed, its contract carried out in two regions.
            await act(conn, done_process, "NOTICE", amount=30_000, deadline=now - dt.timedelta(days=200))
            await act(conn, done_process, "CONTRACT", amount=28_000, places=regions, supplier=winner)

        async with engine.connect() as conn:
            context = Context(conn=conn, workspace=Workspace(tenant_id=uuid.uuid4()), page=PageFilters(),
                              today=dt.datetime.now(dt.timezone.utc).date(), regions=[{"code": regions[0], "name": f"Περιφέρεια {token} 0"}])
            resolved = await resolve_scope(context, topic=f"χαρτογράφηση {token}", whole_history=True)
            assert resolved.scope.cpv_likes == (code.rstrip("0") + "%",)

            found = await queries.open_tenders(conn, tenant_id=context.workspace.tenant_id, scope=resolved.scope,
                                               within_days=None, verdict=None)
            assert found["total"] == 1 and found["rows"][0]["process_id"] == str(open_process)
            assert found["rows"][0]["budget"] == 50_000
            soon = await queries.open_tenders(conn, tenant_id=context.workspace.tenant_id, scope=resolved.scope,
                                              within_days=5, verdict=None)
            assert soon == {"total": 0, "rows": []}

            by_adam = await queries.find_tenders(conn, adam)
            assert [item["process_id"] for item in by_adam] == [str(open_process)]
            by_words = await queries.find_tenders(conn, f"χαρτογράφησης {token}")
            assert by_words[0]["process_id"] == str(open_process) and by_words[0]["open"] is True
            assert {item["process_id"] for item in by_words} == {str(open_process), str(done_process)}
            # Title words and a word of the buyer's name ("… της Περιφέρειας Χ"), which no title holds.
            by_buyer = await queries.find_tenders(conn, f"χαρτογράφηση της {place}")
            assert by_buyer and by_buyer[0]["process_id"] == str(open_process)
            assert await queries.find_tenders(conn, f"καθαριότητα της {place}") == []

            # Through the tool: the total, Greek verdicts, links to the tender.
            output = await assistant_tools._open_tenders(
                context, {"topic": f"χαρτογράφηση {token}", "region": None, "buyer": None, "within_days": None,
                          "verdict": None, "limit": None})
            assert output.data["open_tenders_total"] == 1 and output.data["rows"][0]["verdict"] is None
            assert output.table["link"]["href"] == "/processes/{process_id}"

            # Per region: the contract counts in both of its regions; the open notice is not an award.
            output = await assistant_tools._regions(
                context, {"topic": f"χαρτογράφηση {token}", "date_from": None, "date_to": None, "whole_history": True})
            assert sorted((row["nuts_code"], row["tenders"]) for row in output.data["rows"]) == sorted(
                [(regions[0], 1), (regions[1], 1)])
            assert {point["label"] for point in output.map} == {f"Περιφέρεια {token} 0", f"Περιφέρεια {token} 1"}
            assert all(point["latitude"] is not None for point in output.map)

            # A region named in words, and one the list does not have.
            in_region = await resolve_scope(context, topic=f"χαρτογράφηση {token}", region=f"περιφερεια {token} 0")
            assert in_region.scope.nuts_code == regions[0]
            unknown = await resolve_scope(context, topic=f"χαρτογράφηση {token}", region="Ατλαντίδα")
            assert unknown.scope.nuts_code is None and unknown.notes

            with pytest.raises(ToolRefusal):
                await resolve_scope(context, topic="και για")
    finally:
        async with engine.begin() as conn:
            await conn.execute(sa.text("DELETE FROM act_locations WHERE act_id = ANY(:acts)"), {"acts": acts})
            for table in (act_identifiers, act_parties, act_cpv_codes):
                await conn.execute(table.delete().where(table.c.act_id.in_(acts)))
            await conn.execute(procurement_acts.delete().where(procurement_acts.c.id.in_(acts)))
            await conn.execute(procurement_processes.delete().where(
                procurement_processes.c.id.in_([open_process, done_process])))
            await conn.execute(entities.delete().where(entities.c.id.in_([buyer, winner])))
            await conn.execute(sa.text("DELETE FROM nuts_areas WHERE code = ANY(:codes)"), {"codes": list(regions)})
            await conn.execute(sa.text("DELETE FROM cpv_codes WHERE code = :code"), {"code": code})
            await conn.execute(sa.delete(source_records).where(source_records.c.id == source_id))
        await engine.dispose()
