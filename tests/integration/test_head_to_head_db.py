"""From an award decision's text to "who beat whom", on a real Postgres.

Every run creates its own buyer and companies, so it can run again."""

from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timezone

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from packages.domain.tables import (
    act_cpv_codes,
    act_parties,
    entities,
    entity_identifiers,
    procurement_acts,
    procurement_processes,
    source_records,
)
from services.analytics.head_to_head import company_head_to_head, market_head_to_head
from services.competitors.bidder_scan import scan_documents

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


def _engine():
    return create_async_engine(DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1))


def _afm(seed: int) -> str:
    """A nine-digit ΑΦΜ with a valid check digit."""
    digits = f"{seed % 10**8:08d}"
    return digits + str(sum(int(d) * 2 ** (8 - i) for i, d in enumerate(digits)) % 11 % 10)


async def _company(conn, name: str, kind: str = "COMPANY") -> uuid.UUID:
    entity_id = uuid.uuid4()
    await conn.execute(entities.insert().values(
        id=entity_id, entity_type=kind, canonical_name=name, normalized_name=name.upper()))
    if kind == "COMPANY":
        afm = _afm(uuid.uuid4().int)
        await conn.execute(entity_identifiers.insert().values(
            id=uuid.uuid4(), entity_id=entity_id, scheme="AFM", value_raw=afm, value_normalized=afm))
    return entity_id


async def _award(conn, *, buyer, winners, text: str, cpv: str, day: date) -> uuid.UUID:
    """One award act with its decision; returns the process."""
    process_id, act_id, source_id, document_id = (uuid.uuid4() for _ in range(4))
    await conn.execute(source_records.insert().values(
        id=source_id, source_system="TEST", resource_type="auction", source_native_id=str(act_id),
        content_sha256=uuid.uuid4().hex, payload_uri=f"test://{act_id}",
        fetched_at=datetime.now(timezone.utc), parse_status="PARSED"))
    await conn.execute(procurement_processes.insert().values(
        id=process_id, public_id=f"h2h-{process_id}", title="Προμήθεια δοκιμής", buyer_entity_id=buyer))
    await conn.execute(procurement_acts.insert().values(
        id=act_id, process_id=process_id, act_type="AWARD", source_record_id=source_id, submission_date=day))
    await conn.execute(act_cpv_codes.insert().values(
        act_id=act_id, cpv_code=cpv, is_primary=True, source_record_id=source_id))
    for winner in winners:
        await conn.execute(act_parties.insert().values(
            id=uuid.uuid4(), act_id=act_id, entity_id=winner, party_role="SUPPLIER", source_record_id=source_id))
    await conn.execute(sa.text(
        """INSERT INTO documents (id, act_id, source_record_id, document_type, object_uri, sha256, text_extraction_status)
           VALUES (:id, :act, :source, 'KHMDHS_AUCTION_PDF', :uri, :sha, 'TEXT_LAYER')"""
    ), {"id": document_id, "act": act_id, "source": source_id, "uri": f"test://{document_id}", "sha": uuid.uuid4().hex * 2})
    await conn.execute(sa.text(
        """INSERT INTO document_pages (id, document_id, page_number, text, extraction_method)
           VALUES (gen_random_uuid(), :id, 1, 'Εξώφυλλο', 'TEXT_LAYER'), (gen_random_uuid(), :id, 2, :text, 'TEXT_LAYER')"""
    ), {"id": document_id, "text": text})
    return process_id


def _offers(*rows: str) -> str:
    return "Υποβλήθηκαν οι κάτωθι προσφορές:\n" + "\n".join(
        f"{i}. {name} {number}" for i, (name, number) in enumerate((r.rsplit(" ", 1) for r in rows), 1)) + "\n\n"


async def test_from_award_decisions_to_head_to_head(monkeypatch):
    tag = uuid.uuid4().hex[:6].upper().translate(str.maketrans("0123456789ABCDEF", "ΓΔΖΘΛΞΠΣΦΨΒΚΜΝΡΤ"))
    cpv = f"45{uuid.uuid4().int % 10**6:06d}"
    a_name, b_name, c_name = f"ΑΚΡΟΝ{tag} Α.Ε.", f"ΒΕΡΓΑ{tag} Ε.Π.Ε.", f"ΓΚΡΕΚΟ{tag} Ι.Κ.Ε."
    engine = _engine()
    async with engine.begin() as conn:
        buyer = await _company(conn, f"Δήμος Τεστ {tag}", "PUBLIC_ORGANIZATION")
        a, b, c = [await _company(conn, name) for name in (a_name, b_name, c_name)]
        award = dict(buyer=buyer, cpv=cpv)
        # 1, 2: A beats B twice; 3: B beats A, with C rejected
        first = await _award(conn, **award, winners=[a], day=date(2026, 3, 1), text=_offers(f"{a_name} 510001", f"{b_name} 510002"))
        await _award(conn, **award, winners=[a], day=date(2026, 5, 1), text=_offers(f"{b_name} 520001", f"{a_name} 520002"))
        await _award(conn, **award, winners=[b], day=date(2026, 6, 1), text=_offers(f"{a_name} 530001", f"{b_name} 530002")
                     + f"Απορρίπτεται η προσφορά του οικονομικού φορέα «{c_name}».")
        # 4, 5: one tender in two lots, recorded as two awards with the same list: nobody beat anybody
        lots = _offers(f"{a_name} 540001", f"{b_name} 540002", f"{c_name} 540003")
        await _award(conn, **award, winners=[a], day=date(2026, 7, 1), text="26AWRD01 2026-07-01\n" + lots)
        await _award(conn, **award, winners=[b], day=date(2026, 7, 2), text="26AWRD02 2026-07-02\n" + lots)
        # ΚΗΜΔΗΣ has only A as winner, but the decision also awards items to C
        await _award(conn, **award, winners=[a], day=date(2026, 7, 5), text=_offers(f"{a_name} 560001", f"{c_name} 560002")
                     + f"Τα είδη 1-4 κατακυρώνονται στην εταιρεία {a_name} και το είδος 5 στην εταιρεία {c_name}.")
        # 6: the decision quotes a list of another tender, without this winner
        await _award(conn, **award, winners=[c], day=date(2026, 8, 1), text=_offers(f"{a_name} 550001", f"{b_name} 550002"))
    async with engine.connect() as conn:
        totals = await scan_documents(conn, limit=100_000)
        assert totals["documents read"] >= 7 and totals["losing bidders linked"] >= 7
        assert (await scan_documents(conn, limit=100_000))["documents read"] == 0  # read once
        await conn.execute(sa.text("REFRESH MATERIALIZED VIEW process_rollups"))
        await conn.commit()

        record = await company_head_to_head(conn, a)
        assert (record["tenders_with_bidders"], record["single_winner_tenders"], record["lot_tenders"]) == (5, 3, 2)
        assert (record["won"], record["lost"], record["win_rate_pct"]) == (2, 1, None)  # 3 tenders: too few for a rate
        rivals = {r["company_id"]: r for r in record["rivals"]}
        assert (rivals[b]["met"], rivals[b]["won"], rivals[b]["lost"], rivals[b]["lots"]) == (4, 2, 1, 1)
        assert (rivals[c]["met"], rivals[c]["won"], rivals[c]["lots"], rivals[c]["other_won"]) == (3, 0, 2, 1)
        assert rivals[b]["last_met"] == date(2026, 7, 2)
        oldest = (await company_head_to_head(conn, a, examples=10))["rivals"][0]["tenders"][-1]
        assert (oldest["process_id"], oldest["outcome"], oldest["page"]) == (first, "WON", 2)
        assert b_name.split()[0] in oldest["quote"]

        mirrored = {r["company_id"]: r for r in (await company_head_to_head(conn, b))["rivals"]}
        assert (mirrored[a]["won"], mirrored[a]["lost"]) == (1, 2)
        assert (await company_head_to_head(conn, a, cpv_prefix="99"))["tenders_with_bidders"] == 0

        market = await market_head_to_head(conn, cpv_prefix=cpv)
        assert (market["tenders_with_bidders"], market["single_winner_tenders"]) == (5, 3)
        assert [(p["winner_id"], p["loser_id"], p["times"]) for p in market["pairs"]] == [(a, b, 2), (b, a, 1), (b, c, 1)]
        assert {row["company_id"]: (row["offers"], row["won"]) for row in market["bidders"]} == {a: (3, 2), b: (3, 1), c: (1, 0)}
    await engine.dispose()

    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("PROCINTEL_DEV_AUTH", "true")
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(uuid.uuid4()))
    monkeypatch.setenv("PROCINTEL_DEV_EMAIL", f"h2h-{uuid.uuid4().hex}@example.test")
    from apps.api.main import app

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        body = (await client.get(f"/v1/companies/{a}/head-to-head")).json()
        assert body["won"] == 2 and body["rivals"][0]["name"] == b_name
        assert (await client.get(f"/v1/companies/{a}/head-to-head?cpv=x")).status_code == 422
        assert (await client.get(f"/v1/companies/{uuid.uuid4()}/head-to-head")).status_code == 404
        assert (await client.get(f"/v1/markets/cpv/{cpv}/head-to-head")).json()["pairs"][0]["times"] == 2
