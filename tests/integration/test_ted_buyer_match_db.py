"""TED's buyer lookup on a real database: a ΚΗΜΔΗΣ process belongs to the
notice's buyer when its summary names the buyer or, failing that, when one
of its acts lists the buyer as BUYER or CONTRACTING_AUTHORITY. A supplier
role, a merged process, another buyer or a date outside the window does not
count, and more than one candidate means no match.

The lookup was rewritten on 21 Dec 2026 to use the buyer indexes (the old
OR + EXISTS form scanned every act for each notice); this test pins the
meaning it had before. Everything runs inside one transaction that is rolled
back."""

from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import create_async_engine

from packages.domain.tables import (
    act_cpv_codes,
    act_parties,
    entities,
    procurement_acts,
    procurement_processes,
    source_records,
)
from services.ingestion.connectors.ted.resolve import (
    _buyer_match_clause,
    _find_candidate_process,
    _find_candidate_process_by_title_amount,
)

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")

NOTICE_DATE = date(2026, 3, 5)


def test_the_buyer_lookup_is_not_correlated_with_the_outer_query() -> None:
    sql = str(_buyer_match_clause(uuid.uuid4()).compile(dialect=postgresql.dialect()))
    assert "procurement_processes.id IN" in sql
    assert "FROM procurement_processes AS buyer_match_process" in sql
    assert "EXISTS" not in sql and " OR " not in sql


async def test_the_buyer_is_found_on_the_summary_or_on_the_act_parties() -> None:
    engine = create_async_engine((DATABASE_URL or "").replace("postgresql://", "postgresql+asyncpg://", 1))
    source, buyer, other = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    async def process(conn, *, summary_buyer, cpv, on, title, amount, party=None, status="ACTIVE") -> uuid.UUID:
        process_id, act_id = uuid.uuid4(), uuid.uuid4()
        await conn.execute(procurement_processes.insert().values(
            id=process_id, public_id=f"tedbuyer-{process_id}", title=title,
            buyer_entity_id=summary_buyer, record_status=status,
        ))
        await conn.execute(procurement_acts.insert().values(
            id=act_id, process_id=process_id, act_type="CONTRACT", title=title, source_record_id=source,
            publication_date=on, amount_gross=Decimal(amount),
        ))
        await conn.execute(act_cpv_codes.insert().values(act_id=act_id, cpv_code=cpv, is_primary=True,
                                                         source_record_id=source))
        if party is not None:
            entity_id, role = party
            await conn.execute(act_parties.insert().values(id=uuid.uuid4(), act_id=act_id, entity_id=entity_id,
                                                           party_role=role, source_record_id=source))
        return process_id

    try:
        async with engine.connect() as conn:
            await conn.begin()
            await conn.execute(source_records.insert().values(
                id=source, source_system="TEST", resource_type="contract", source_native_id=str(source),
                content_sha256=uuid.uuid4().hex, payload_uri=f"test://{source}",
                fetched_at=datetime.now(timezone.utc), parse_status="PARSED",
            ))
            await conn.execute(entities.insert(), [
                {"id": buyer, "entity_type": "PUBLIC_BODY", "canonical_name": "Φορέας Αντιστοίχισης TED",
                 "normalized_name": "φορεας αντιστοιχισης ted"},
                {"id": other, "entity_type": "PUBLIC_BODY", "canonical_name": "Άλλος Φορέας TED",
                 "normalized_name": "αλλος φορεας ted"},
            ])
            # On the summary.
            by_summary = await process(conn, summary_buyer=buyer, cpv="72500000", on=date(2026, 3, 1),
                                       title="Συντήρηση πληροφοριακού συστήματος", amount="100000")
            # Only on an act's parties, in both buyer roles.
            by_party = await process(conn, summary_buyer=None, cpv="79000000", on=date(2026, 3, 10),
                                     title="Υπηρεσίες καθαριότητας κτιρίων", amount="50000",
                                     party=(buyer, "BUYER"))
            as_authority = await process(conn, summary_buyer=None, cpv="33000000", on=date(2026, 2, 1),
                                         title="Προμήθεια ιατρικών αναλωσίμων", amount="20000",
                                         party=(buyer, "CONTRACTING_AUTHORITY"))
            # Not the buyer's: another buyer's process where the buyer is a supplier.
            supplied = await process(conn, summary_buyer=other, cpv="72500000", on=date(2026, 3, 2),
                                     title="Συντήρηση πληροφοριακού συστήματος", amount="100000",
                                     party=(buyer, "SUPPLIER"))
            # Not counted: merged, or outside the 180-day window.
            await process(conn, summary_buyer=buyer, cpv="79000000", on=date(2026, 3, 8),
                          title="Υπηρεσίες καθαριότητας κτιρίων", amount="50000", status="MERGED")
            await process(conn, summary_buyer=None, cpv="45000000", on=date(2024, 1, 10),
                          title="Οδοποιία", amount="900000", party=(buyer, "BUYER"))

            async def by_cpv(entity_id: uuid.UUID, *cpv: str) -> uuid.UUID | None:
                return await _find_candidate_process(conn, buyer_entity_id=entity_id, cpv_codes=list(cpv),
                                                      publication_date=NOTICE_DATE)

            assert await by_cpv(buyer, "72500000") == by_summary
            assert await by_cpv(buyer, "79000000") == by_party
            assert await by_cpv(buyer, "33000000") == as_authority
            assert await by_cpv(buyer, "45000000") is None
            assert await by_cpv(buyer, "72500000", "79000000") is None
            assert await by_cpv(other, "72500000") == supplied

            assert await _find_candidate_process_by_title_amount(
                conn, buyer_entity_id=buyer, title="Υπηρεσίες καθαριότητας κτιρίων", amount=Decimal("52000"),
                publication_date=NOTICE_DATE,
            ) == by_party
            assert await _find_candidate_process_by_title_amount(
                conn, buyer_entity_id=buyer, title="Συντήρηση πληροφοριακού συστήματος", amount=Decimal("100000"),
                publication_date=NOTICE_DATE,
            ) == by_summary
            assert await _find_candidate_process_by_title_amount(
                conn, buyer_entity_id=other, title="Υπηρεσίες καθαριότητας κτιρίων", amount=Decimal("50000"),
                publication_date=NOTICE_DATE,
            ) is None
            await conn.rollback()
    finally:
        await engine.dispose()
