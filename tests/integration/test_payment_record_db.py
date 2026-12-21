"""A buyer's payment and contract record read from the database: linked
payments give the low end, unlinked payments to the same supplier the high
end; terminations count, data corrections don't; kept once a day; served by
the API and used by the verdict's buyer answer."""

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
    act_links,
    act_parties,
    buyer_payment_records,
    entities,
    procurement_acts,
    procurement_processes,
    source_records,
)
from services.analytics import payment_record
from services.analytics.payment_record import Range, buyer_payment_record
from services.product.tender_decision import load_tender_facts
from services.product.verdict import decide

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")

TODAY = date(2026, 12, 20)


async def test_buyer_payment_record(monkeypatch) -> None:
    engine = create_async_engine((DATABASE_URL or "").replace("postgresql://", "postgresql+asyncpg://", 1))
    tenant, source, buyer = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    suppliers = [uuid.uuid4() for _ in range(13)]
    token = uuid.uuid4().hex[:8]
    processes: list[uuid.UUID] = []
    acts: list[uuid.UUID] = []
    monkeypatch.setenv("PROCINTEL_DEV_AUTH", "true")
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(tenant))
    monkeypatch.setenv("PROCINTEL_DEV_EMAIL", f"{token}@example.test")
    payment_record._CACHE.clear()

    async def process() -> uuid.UUID:
        pid = uuid.uuid4()
        processes.append(pid)
        await conn.execute(procurement_processes.insert().values(
            id=pid, public_id=f"pay-{pid}", title=f"Πληρωμές {token}", buyer_entity_id=buyer))
        return pid

    async def act(pid: uuid.UUID, act_type: str, on: date, amount: str | None, supplier: uuid.UUID | None,
                  *, ends: date | None = None, details: dict | None = None, deadline: datetime | None = None) -> uuid.UUID:
        act_id = uuid.uuid4()
        acts.append(act_id)
        await conn.execute(procurement_acts.insert().values(
            id=act_id, process_id=pid, act_type=act_type, title=f"Πληρωμές {token}", publication_date=on,
            submission_date=on, amount_net=Decimal(amount) if amount else None, end_date=ends,
            submission_deadline=deadline, source_record_id=source, source_details=details or {},
        ))
        if supplier is not None:
            await conn.execute(act_parties.insert().values(
                id=uuid.uuid4(), act_id=act_id, entity_id=supplier, party_role="SUPPLIER"))
        return act_id

    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("INSERT INTO tenants (id, name, plan) VALUES (:id, :name, 'PROFESSIONAL')"),
                               {"id": tenant, "name": token})
            await conn.execute(source_records.insert().values(
                id=source, source_system="KHMDHS", resource_type="contract", source_native_id=token,
                content_sha256=uuid.uuid4().hex * 2, payload_uri=f"test://{token}",
                fetched_at=datetime.now(timezone.utc), license_code="TEST", attribution_text="Payments fixture",
                parse_status="PARSED",
            ))
            await conn.execute(entities.insert(), [
                {"id": buyer, "entity_type": "PUBLIC_BODY", "canonical_name": f"ΦΟΡΕΑΣ {token}",
                 "normalized_name": f"φορεας {token}"},
                *({"id": s, "entity_type": "COMPANY", "canonical_name": f"ΑΝΑΔΟΧΟΣ {n} {token}",
                   "normalized_name": f"αναδοχος {n} {token}"} for n, s in enumerate(suppliers)),
            ])
            contracts = []
            for n in range(10):
                pid = await process()
                signed = date(2026, 2, 1) + timedelta(days=10 * n)
                contracts.append(await act(pid, "CONTRACT", signed, "10000", suppliers[n], ends=date(2026, 8, 31)))
                if n < 4:      # paid through a payment the source links to the contract
                    await act(pid, "PAYMENT", signed + timedelta(days=40), "10000", suppliers[n])
                elif n < 7:    # paid to the same supplier, linked to no contract
                    loose = await process()
                    await act(loose, "PAYMENT", signed + timedelta(days=40), "10000", suppliers[n])
                elif n == 9:   # later amended to 12,000
                    newer = await act(pid, "CONTRACT", signed + timedelta(days=60), "12000", suppliers[n],
                                      ends=date(2026, 8, 31))
                    await conn.execute(act_links.insert().values(
                        id=uuid.uuid4(), from_act_id=newer, to_act_id=contracts[-1], link_type="AMENDS",
                        link_method="TEST", confidence=1, evidence={}, created_by="test"))
            # Ended by the buyer, paid once: counts in time, not in full.
            pid = await process()
            await act(pid, "CONTRACT", date(2026, 3, 1), "10000", suppliers[10], ends=date(2026, 8, 31),
                      details={"cancelled": True, "cancellation_type": "Λύση Σύμβασης"})
            await act(pid, "PAYMENT", date(2026, 3, 20), "3000", suppliers[10])
            # A data correction: left out everywhere.
            pid = await process()
            await act(pid, "CONTRACT", date(2026, 3, 1), "10000", suppliers[11], ends=date(2026, 8, 31),
                      details={"cancelled": True, "cancellation_type": "Ακύρωση λόγω λανθασμένης καταχώρησης"})
            # Signed before payments were published: counts for changes, not for payments.
            pid = await process()
            await act(pid, "CONTRACT", date(2025, 9, 1), "1000", suppliers[12])
            # The open tender whose verdict asks about this buyer.
            tender = await process()
            notice = await act(tender, "NOTICE", TODAY - timedelta(days=2), "50000", None,
                               deadline=datetime.now(timezone.utc) + timedelta(days=20))
            await conn.execute(act_cpv_codes.insert().values(act_id=notice, cpv_code="72000000"))

        async with engine.connect() as conn:
            record = await buyer_payment_record(conn, buyer, today=TODAY)
        assert record.contracts == 12   # 10 + the ended one + the one from 2025; not the correction
        assert record.paid_in_time == Range(low_n=5, high_n=8, sample=11)
        assert record.paid_in_full == Range(low_n=4, high_n=7, sample=10)
        assert (record.amended, record.raised, record.extended, record.terminated) == (1, 1, 0, 1)

        # Kept for the day: read back from the table, not measured again.
        async with engine.begin() as conn:
            stored = (await conn.execute(sa.select(buyer_payment_records.c.computed_on, buyer_payment_records.c.record)
                                         .where(buyer_payment_records.c.buyer_entity_id == buyer))).one()
            assert stored.computed_on == TODAY and stored.record["contracts"] == 12
            await conn.execute(buyer_payment_records.update().where(
                buyer_payment_records.c.buyer_entity_id == buyer).values(record={**stored.record, "contracts": 99}))
        payment_record._CACHE.clear()
        async with engine.connect() as conn:
            assert (await buyer_payment_record(conn, buyer, today=TODAY)).contracts == 99
            fresh = await buyer_payment_record(conn, buyer, today=TODAY, use_cache=False)
        assert fresh.contracts == 12
        async with engine.begin() as conn:
            await conn.execute(sa.delete(buyer_payment_records).where(buyer_payment_records.c.buyer_entity_id == buyer))
        payment_record._CACHE.clear()

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(f"/v1/buyers/{buyer}/payment-record")
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["record"]["paid_in_time"] == {"low_n": 5, "high_n": 8, "sample": 11}
            assert any(note.startswith("Πρώτη πληρωμή μέσα σε 90 ημέρες από την υπογραφή: 45–73%")
                       for note in body["notes"])
            assert any("«Λύση Σύμβασης» σε 1 από τις 12" in note for note in body["notes"])
            assert (await client.get(f"/v1/buyers/{uuid.uuid4()}/payment-record")).status_code == 404

        async with engine.connect() as conn:
            facts = await load_tender_facts(
                conn, process_id=tender, tenant_id=tenant, title=f"Πληρωμές {token}", budget=None,
                deadline=datetime.now(timezone.utc) + timedelta(days=20), requirements=[],
            )
        assert facts.payment_record is not None and facts.payment_record.contracts == 12
        answer = next(answer for answer in decide(facts, None).answers if answer.key == "buyer")
        assert "Πρώτη πληρωμή μέσα σε 90 ημέρες" in answer.answer
        assert "Πληρώνει συνήθως" not in answer.answer
    finally:
        payment_record._CACHE.clear()
        async with engine.begin() as conn:
            await conn.execute(sa.delete(buyer_payment_records).where(buyer_payment_records.c.buyer_entity_id == buyer))
            await conn.execute(sa.delete(act_links).where(act_links.c.from_act_id.in_(acts)))
            for table in (act_parties, act_cpv_codes):
                await conn.execute(sa.delete(table).where(table.c.act_id.in_(acts)))
            await conn.execute(sa.delete(procurement_acts).where(procurement_acts.c.id.in_(acts)))
            await conn.execute(sa.delete(procurement_processes).where(procurement_processes.c.id.in_(processes)))
            await conn.execute(sa.delete(entities).where(entities.c.id.in_([buyer, *suppliers])))
            await conn.execute(sa.delete(source_records).where(source_records.c.id == source))
        await engine.dispose()
