"""What changed on a tender and what happened around it, read from the
database: amendments by link, the source's own cancellation words, contract
changes, payments, the buyer's similar purchases, press and ΓΕΜΗ status.
Served by the API and summarised in the verdict."""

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
    act_identifiers,
    act_links,
    act_parties,
    entities,
    entity_company_snapshots,
    media_articles,
    media_mentions,
    procurement_acts,
    procurement_processes,
    source_records,
)
from services.product.tender_decision import load_tender_facts
from services.product.verdict import decide
from services.product.what_changed import tender_changes

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")

PUBLISHED = date(2026, 3, 2)
CAUSAL = ("επειδή", "εξαιτίας", "γι' αυτό", "οπότε", "αιτία")


def at(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc)


async def test_changes_and_what_happened_around_a_tender(monkeypatch) -> None:
    engine = create_async_engine((DATABASE_URL or "").replace("postgresql://", "postgresql+asyncpg://", 1))
    tenant, source, buyer, supplier = (uuid.uuid4() for _ in range(4))
    target, earlier, unrelated = (uuid.uuid4() for _ in range(3))
    token = uuid.uuid4().hex[:8]
    acts: list[uuid.UUID] = []
    article = uuid.uuid4()
    monkeypatch.setenv("PROCINTEL_DEV_AUTH", "true")
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(tenant))
    monkeypatch.setenv("PROCINTEL_DEV_EMAIL", f"{token}@example.test")

    async def act(process: uuid.UUID, act_type: str, on: date, *, amount: str | None = None,
                  due: date | None = None, end: date | None = None, details: dict | None = None,
                  winner: bool = False, title: str = "Συντήρηση πληροφοριακού συστήματος δήμου") -> uuid.UUID:
        act_id = uuid.uuid4()
        acts.append(act_id)
        await conn.execute(procurement_acts.insert().values(
            id=act_id, process_id=process, act_type=act_type, title=f"{title} {token}", publication_date=on,
            amount_net=Decimal(amount) if amount else None, submission_deadline=at(due) if due else None,
            end_date=end, source_record_id=source, source_details=details or {},
        ))
        adam = f"26{act_type[:4]}{act_id.hex[:10]}".upper()
        await conn.execute(act_identifiers.insert().values(
            id=uuid.uuid4(), act_id=act_id, scheme="ADAM", value_raw=adam, value_normalized=adam,
        ))
        await conn.execute(act_cpv_codes.insert().values(act_id=act_id, cpv_code="72267000", is_primary=True))
        if winner:
            await conn.execute(act_parties.insert().values(
                id=uuid.uuid4(), act_id=act_id, entity_id=supplier, party_role="SUPPLIER",
            ))
        return act_id

    async def link(new: uuid.UUID, old: uuid.UUID, link_type: str = "AMENDS") -> None:
        await conn.execute(act_links.insert().values(
            id=uuid.uuid4(), from_act_id=new, to_act_id=old, link_type=link_type, link_method="TEST",
            confidence=1, evidence={}, created_by="test",
        ))

    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("INSERT INTO tenants (id, name, plan) VALUES (:id, :name, 'PROFESSIONAL')"),
                               {"id": tenant, "name": token})
            await conn.execute(source_records.insert().values(
                id=source, source_system="KHMDHS", resource_type="NOTICE", source_native_id=token,
                content_sha256=uuid.uuid4().hex * 2, payload_uri=f"test://{token}",
                fetched_at=datetime.now(timezone.utc), license_code="TEST", attribution_text="What changed fixture",
                parse_status="PARSED",
            ))
            await conn.execute(entities.insert(), [
                {"id": buyer, "entity_type": "PUBLIC_BODY", "canonical_name": f"ΔΗΜΟΣ {token}",
                 "normalized_name": f"δημος {token}"},
                {"id": supplier, "entity_type": "COMPANY", "canonical_name": f"ΑΛΦΑ {token} ΑΕ",
                 "normalized_name": f"αλφα {token} αε"},
            ])
            title = f"Συντήρηση πληροφοριακού συστήματος δήμου {token}"
            await conn.execute(procurement_processes.insert(), [
                {"id": target, "public_id": f"chg-{target}", "title": title, "normalized_title": title.lower(),
                 "buyer_entity_id": buyer, "primary_cpv_code": "72267000"},
                {"id": earlier, "public_id": f"chg-{earlier}", "title": f"{title} 2025",
                 "normalized_title": f"{title} 2025".lower(), "buyer_entity_id": buyer,
                 "primary_cpv_code": "72267000"},
                {"id": unrelated, "public_id": f"chg-{unrelated}", "title": f"Καθαρισμός κτιρίων {token}",
                 "normalized_title": f"καθαρισμός κτιρίων {token}", "buyer_entity_id": buyer,
                 "primary_cpv_code": "72267000"},
            ])
            # A year earlier: the same kind of purchase, cancelled by the buyer.
            await act(earlier, "NOTICE", PUBLISHED - timedelta(days=365), amount="80000",
                      due=PUBLISHED - timedelta(days=335), title="Συντήρηση πληροφοριακού συστήματος δήμου 2025",
                      details={"cancelled": True, "cancellation_date": "2025-04-01T10:00:00",
                               "cancellation_type": "Ματαίωση διαδικασίας", "cancellation_reason": "Άγονος"})
            # Same buyer and CPV, different work: not similar.
            await act(unrelated, "NOTICE", PUBLISHED - timedelta(days=200), amount="5000",
                      due=PUBLISHED - timedelta(days=170), title="Καθαρισμός κτιρίων")

            first = await act(target, "NOTICE", PUBLISHED, amount="100000", due=date(2026, 4, 1))
            second = await act(target, "NOTICE", PUBLISHED + timedelta(days=12), amount="100000",
                               due=date(2026, 4, 15))
            await link(second, first)
            # A third version that leaves the budget out (0) and keeps the deadline day: no budget change.
            third = await act(target, "NOTICE", PUBLISHED + timedelta(days=13), amount="0", due=date(2026, 4, 15))
            await link(third, second)
            await act(target, "AWARD", date(2026, 5, 10), amount="92000", winner=True,
                      details={"bids_submitted": "2"})
            signed = await act(target, "CONTRACT", date(2026, 5, 20), amount="92000", end=date(2026, 12, 31),
                               winner=True)
            changed = await act(target, "CONTRACT", date(2026, 11, 20), amount="101200", end=date(2027, 6, 30),
                                winner=True)
            await link(changed, signed)
            for n, amount in enumerate(("20000", "30000")):
                await act(target, "PAYMENT", date(2026, 7, 1) + timedelta(days=60 * n), amount=amount, winner=True)
            # A payment the source marks cancelled, and one cancelled by a later record: neither counts.
            await act(target, "PAYMENT", date(2026, 8, 1), amount="99999", winner=True, details={"cancelled": True})
            dropped = await act(target, "PAYMENT", date(2026, 8, 2), amount="77777", winner=True)
            canceller = await act(target, "PAYMENT", date(2026, 8, 3), amount=None, winner=True)
            await link(canceller, dropped, "CANCELS")

            await conn.execute(media_articles.insert().values(
                id=article, url=f"https://news.example.test/{token}", source_domain="news.example.test",
                scope="NATIONAL", discovered_via="FEED", title="Νέο σύστημα στον δήμο",
                published_at=at(date(2026, 6, 1)),
            ))
            await conn.execute(media_mentions.insert().values(
                id=uuid.uuid4(), article_id=article, entity_id=supplier, matched_name=f"ΑΛΦΑ {token} ΑΕ",
                confidence=Decimal("0.9"),
            ))
            await conn.execute(entity_company_snapshots.insert().values(
                id=uuid.uuid4(), entity_id=supplier, company_status="IN_LIQUIDATION", last_status_change=date(2026, 10, 1),
                observed_at=at(date(2026, 10, 2)), valid_from=at(date(2026, 10, 2)), is_current=True,
            ))
            await conn.execute(sa.text("REFRESH MATERIALIZED VIEW process_rollups"))

        async with engine.connect() as conn:
            found = await tender_changes(conn, target, today=date(2026, 12, 20))
        assert found is not None
        changes = found.changes
        assert ("Η προθεσμία μετατέθηκε με τροποποίηση: από 01/04/2026 σε 15/04/2026 "
                "(η προκήρυξη άλλαξε 2 φορές).") in changes
        assert not any("προϋπολογισμός άλλαξε" in change for change in changes)
        assert ("Η σύμβαση τροποποιήθηκε 1 φορά: αξία από 92.000 € σε 101.200 €, λήξη από 31/12/2026 "
                "σε 30/06/2027.") in changes
        assert ("Την προηγούμενη φορά που ο φορέας αγόρασε κάτι παρόμοιο (03/2025, «Συντήρηση πληροφοριακού "
                f"συστήματος δήμου {token} 2025»): ακυρώθηκε. Ο προϋπολογισμός ήταν 80.000 €· "
                "τώρα 100.000 € (+25%).") in changes

        events = {(event.scope, event.kind): event for event in found.events}
        assert events[("TENDER", "AWARDED")].text == f"Κατακύρωση σε ΑΛΦΑ {token} ΑΕ με 92.000 € (2 προσφορές)."
        payments = [event for event in found.events if event.kind == "PAID"]
        assert payments[-1].text == "Πληρωμές ως εδώ: 50.000 € σε 2 πληρωμές (49% της αξίας της σύμβασης)."
        similar = [event for event in found.events if event.kind == "SIMILAR"]
        assert [event.process_id for event in similar] == [str(earlier)]  # not the cleaning contract
        assert events[("AROUND", "MEDIA")].url == f"https://news.example.test/{token}"
        assert events[("AROUND", "COMPANY_STATUS")].text == (
            f"Η κατάσταση της επιχείρησης ΑΛΦΑ {token} ΑΕ στο ΓΕΜΗ έγινε «Υπό Εκκαθάριση».")
        assert [event.on for event in found.events] == sorted(event.on for event in found.events)
        for text in [*changes, *(event.text for event in found.events)]:
            assert not any(word in text.casefold() for word in CAUSAL), text

        # The earlier tender's own page quotes the source's words for its cancellation.
        async with engine.connect() as conn:
            before = await tender_changes(conn, earlier, today=date(2026, 12, 20))
        assert before.changes[0] == ("Ακυρώθηκε η προκήρυξη στις 01/04/2025. Η πηγή γράφει: "
                                     "«Ματαίωση διαδικασίας» – «Άγονος».")

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(f"/v1/processes/{target}/changes")
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["changes"] == changes
            assert {event["scope"] for event in body["events"]} == {"TENDER", "AROUND"}
            assert body["note"].startswith("Δείχνουμε τι έγινε και πότε")
            assert (await client.get(f"/v1/processes/{uuid.uuid4()}/changes")).status_code == 404

        async with engine.connect() as conn:
            facts = await load_tender_facts(
                conn, process_id=target, tenant_id=tenant, title=title, budget=None,
                deadline=at(date(2026, 4, 15)), requirements=[],
            )
        assert facts.changes and facts.changes[0].startswith("Η προθεσμία μετατέθηκε")
        answer = next(answer for answer in decide(facts, None).answers if answer.key == "changed")
        assert answer.question == "Τι άλλαξε;" and "01/04/2026 σε 15/04/2026" in answer.answer
    finally:
        async with engine.begin() as conn:
            await conn.execute(sa.delete(media_articles).where(media_articles.c.id == article))
            await conn.execute(sa.delete(entity_company_snapshots).where(entity_company_snapshots.c.entity_id == supplier))
            await conn.execute(sa.delete(act_links).where(act_links.c.from_act_id.in_(acts)))
            for table in (act_parties, act_cpv_codes, act_identifiers):
                await conn.execute(sa.delete(table).where(table.c.act_id.in_(acts)))
            await conn.execute(sa.delete(procurement_acts).where(procurement_acts.c.id.in_(acts)))
            await conn.execute(sa.delete(procurement_processes).where(
                procurement_processes.c.id.in_([target, earlier, unrelated])))
            await conn.execute(sa.delete(entities).where(entities.c.id.in_([buyer, supplier])))
            await conn.execute(sa.delete(source_records).where(source_records.c.id == source))
            await conn.execute(sa.text("REFRESH MATERIALIZED VIEW process_rollups"))
        await engine.dispose()
