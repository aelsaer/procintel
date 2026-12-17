"""Grouping ΚΗΜΔΗΣ records from their references, on a real Postgres."""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from services.ingestion.connectors.khmdhs.db_writer import ingest_khmdhs_record
from services.ingestion.connectors.khmdhs.references import link_acts, read_references

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


async def _load(conn, resource: str, adam: str, *, uri: str | None = None, **fields) -> None:
    raw = {"referenceNumber": adam, "organizationVatNumber": "090000045", "organizationName": "Δήμος Δοκιμής", **fields}
    await ingest_khmdhs_record(
        conn, resource=resource, raw_record=raw, payload_uri=uri or f"test://{adam}", content_sha256=uuid.uuid4().hex,
        http_status=200, fetched_at=datetime.now(timezone.utc))


async def _processes(conn, *adams: str) -> list[uuid.UUID | None]:
    rows = {row.v: row.process_id for row in await conn.execute(sa.text(
        "SELECT i.value_normalized AS v, a.process_id FROM act_identifiers i JOIN procurement_acts a ON a.id = i.act_id"
        " WHERE i.scheme = 'ADAM' AND i.value_normalized = ANY(:adams)"), {"adams": list(adams)})}
    return [rows[adam] for adam in adams]


async def test_records_are_grouped_as_they_arrive_without_lookups(tmp_path):
    n = uuid.uuid4().int % 10**8
    req, proc, awd_1, awd_2, con, pay, direct = (
        f"26{kind}{n + i:09d}" for i, kind in enumerate(("REQ", "PROC", "AWRD", "AWRD", "SYMV", "PAY", "AWRD")))
    engine = create_async_engine(DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1))
    async with engine.connect() as conn:
        # two lots of one tender, whose notice has not been loaded, and a direct award
        await _load(conn, "auction", awd_1, noticeRefNo=proc, title="Τμήμα 1", totalCostWithVAT=100)
        await _load(conn, "auction", awd_2, noticeRefNo=proc, title="Τμήμα 2")
        await _load(conn, "auction", direct, title="Απευθείας ανάθεση")
        await conn.commit()
        assert await _processes(conn, awd_1) == [None]
        planned = await link_acts(conn, dry_run=True)
        assert planned["would link acts"] >= 3 and await _processes(conn, awd_1) == [None]  # nothing written
        totals = await link_acts(conn)
        assert totals["acts linked"] >= 3
        lot_1, lot_2, alone = await _processes(conn, awd_1, awd_2, direct)
        assert lot_1 == lot_2 is not None and alone not in (None, lot_1)
        process = (await conn.execute(sa.text("SELECT * FROM procurement_processes WHERE id = :id"), {"id": lot_1})).one()
        assert process.lifecycle_status == "AWARDED" and process.title in {"Τμήμα 1", "Τμήμα 2"}
        assert process.buyer_entity_id is not None

        # a contract and payment that only know each other: their own process for now
        await _load(conn, "contract", con, title="Σύμβαση", totalCostWithVAT=90)
        await _load(conn, "payment", pay, contractRefNo=con)
        await link_acts(conn)
        separate, paid = await _processes(conn, con, pay)
        assert separate == paid not in (None, lot_1)

        # the notice arrives and names everything: one procurement, with an audited merge
        await _load(conn, "notice", proc, title="Διακήρυξη", auctionRefNo=[awd_1, awd_2], approvedRequests=[{"code": req}])
        await _load(conn, "auction", awd_1, noticeRefNo=proc, contractRefNo=[con], title="Τμήμα 1", totalCostWithVAT=100)
        totals = await link_acts(conn)
        assert totals["processes merged"] >= 1
        assert len(set(await _processes(conn, proc, awd_1, awd_2, con, pay))) == 1
        assert (await conn.execute(sa.text("SELECT count(*) FROM process_merge_log WHERE evidence->>'link_method' = 'KHMDHS_REFERENCE'"
                                           " AND (surviving_process_id = ANY(:ids) OR merged_process_id = ANY(:ids))"),
                                   {"ids": [lot_1, separate]})).scalar_one() == 1
        links = {(row.source, row.link_type, row.target) for row in await conn.execute(sa.text(
            """SELECT f.value_normalized AS source, l.link_type, t.value_normalized AS target FROM act_links l
               JOIN act_identifiers f ON f.act_id = l.from_act_id JOIN act_identifiers t ON t.act_id = l.to_act_id
               WHERE f.value_normalized = ANY(:adams)"""), {"adams": [proc, awd_1, awd_2, con, pay]})}
        assert links == {(awd_1, "AWARDS", proc), (awd_2, "AWARDS", proc), (awd_1, "EXECUTES", con), (pay, "PAYS", con)}

        settled = await _processes(conn, proc, direct)
        again = await link_acts(conn)  # nothing left to do
        assert again["acts linked"] == again["processes merged"] == again["links written"] == 0
        assert await _processes(conn, proc, direct) == settled

        # acts stored before references were kept: read them from the raw payload
        raw = tmp_path / "raw" / "khmdhs" / "auction" / "x.json"
        raw.parent.mkdir(parents=True)
        old = f"26AWRD{n + 50:09d}"
        raw.write_text(json.dumps({"referenceNumber": old, "noticeRefNo": proc}), encoding="utf-8")
        await _load(conn, "auction", old, uri="raw/khmdhs/auction/x.json")
        await conn.execute(sa.text("DELETE FROM act_references WHERE act_id IN (SELECT act_id FROM act_identifiers"
                                   " WHERE value_normalized = :adam)"), {"adam": old})
        await conn.commit()
        assert (await read_references(conn, roots=[tmp_path / "raw"]))["acts read"] >= 1
        await link_acts(conn)
        assert await _processes(conn, old) == [settled[0]]
    await engine.dispose()
