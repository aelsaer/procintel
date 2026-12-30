"""cycle_time_metrics keeps one row per purchase, and renewal_signals averages over purchases.

The earlier view joined request x notice x award x contract x payment row by
row. A framework with many lots, contracts and payments then filled it with
every combination (one live purchase had 95,853 rows on 30 Dec 2026), which
weighted the averages by that product and made the nightly refresh ask for
more shared memory than the server has. Everything here runs in one
transaction that is rolled back, materialized view refreshes included.
"""

from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from packages.domain.tables import (
    act_links,
    data_quality_issues,
    entities,
    procurement_acts,
    procurement_processes,
    source_records,
)


DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


def _async_url() -> str:
    assert DATABASE_URL
    return DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)


class _Fixture:
    def __init__(self, source_id: uuid.UUID, today: date) -> None:
        self.source_id = source_id
        self.today = today
        self.acts: list[dict] = []
        self.links: list[dict] = []

    def act(self, process_id: uuid.UUID, act_type: str, **dates: date | None) -> uuid.UUID:
        act_id = uuid.uuid4()
        self.acts.append({
            "id": act_id, "process_id": process_id, "act_type": act_type,
            "source_record_id": self.source_id, "title": f"cycle-time {act_type.lower()}",
            "publication_date": dates.get("published"), "submission_date": dates.get("submitted"),
            "decision_date": dates.get("decided"), "end_date": dates.get("ends"),
        })
        return act_id

    def link(self, from_act: uuid.UUID, to_act: uuid.UUID, link_type: str, confidence: str = "0.99") -> None:
        self.links.append({
            "id": uuid.uuid4(), "from_act_id": from_act, "to_act_id": to_act, "link_type": link_type,
            "link_method": "TEST", "confidence": confidence, "evidence": {}, "created_by": "test",
        })


async def test_one_row_per_purchase_with_first_dates_and_unweighted_buyer_lead_time():
    engine = create_async_engine(_async_url())
    try:
        async with engine.connect() as conn:
            transaction = await conn.begin()
            try:
                today = (await conn.execute(sa.text("SELECT CURRENT_DATE"))).scalar_one()
                source_id, buyer_id = uuid.uuid4(), uuid.uuid4()
                framework, plain, request_only = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
                data = _Fixture(source_id, today)

                await conn.execute(source_records.insert().values(
                    id=source_id, source_system="TEST", resource_type="cycle-time",
                    source_native_id=str(source_id), content_sha256=uuid.uuid4().hex,
                    payload_uri=f"test://{source_id}", fetched_at=datetime.now(timezone.utc),
                    parse_status="PARSED",
                ))
                await conn.execute(entities.insert().values(
                    id=buyer_id, entity_type="PUBLIC_BODY", canonical_name="Cycle-time buyer",
                    normalized_name="cycle-time buyer",
                ))
                await conn.execute(procurement_processes.insert(), [
                    {"id": process_id, "public_id": f"cycle-time-{process_id}", "title": "Cycle-time purchase",
                     "buyer_entity_id": buyer_id}
                    for process_id in (framework, plain, request_only)
                ])

                # A framework: two requests (the request and the approved request)
                # announce one notice, three lots are awarded, each award has two
                # contracts and each contract four payments.
                requests = [data.act(framework, "REQUEST", submitted=date(2026, 1, 1)),
                            data.act(framework, "REQUEST", submitted=date(2026, 1, 5))]
                notice = data.act(framework, "NOTICE", published=date(2026, 1, 11))
                for request in requests:
                    data.link(request, notice, "ANNOUNCES")
                contract_days = {
                    date(2026, 2, 10): (date(2026, 2, 25), date(2026, 3, 5)),
                    date(2026, 2, 20): (date(2026, 3, 10), date(2026, 3, 12)),
                    date(2026, 3, 1): (date(2026, 3, 15), date(2026, 3, 20)),
                }
                first_contract = None
                for award_day, signed in contract_days.items():
                    award = data.act(framework, "AWARD", decided=award_day)
                    data.link(award, notice, "AWARDS")
                    for signed_on in signed:
                        contract = data.act(framework, "CONTRACT", decided=signed_on, ends=today + timedelta(days=30))
                        first_contract = first_contract or contract
                        data.link(award, contract, "EXECUTES")
                        for after in (30, 40, 50, 60):
                            payment = data.act(framework, "PAYMENT", decided=signed_on + timedelta(days=after))
                            data.link(payment, contract, "PAYS")
                # Ignored: an earlier award reached only through a weak link, and an
                # earlier payment with an open ERROR issue.
                weak_award = data.act(framework, "AWARD", decided=date(2026, 1, 15))
                data.link(weak_award, notice, "AWARDS", confidence="0.5000")
                flagged_payment = data.act(framework, "PAYMENT", decided=date(2026, 3, 1))
                data.link(flagged_payment, first_contract, "PAYS")

                # A plain purchase of the same buyer, without payments yet.
                request = data.act(plain, "REQUEST", submitted=date(2026, 4, 1))
                plain_notice = data.act(plain, "NOTICE", published=date(2026, 4, 11))
                award = data.act(plain, "AWARD", decided=date(2026, 5, 1))
                contract = data.act(plain, "CONTRACT", decided=date(2026, 5, 11))
                data.link(request, plain_notice, "ANNOUNCES")
                data.link(award, plain_notice, "AWARDS")
                data.link(award, contract, "EXECUTES")

                # A request that has not gone further.
                data.act(request_only, "REQUEST", submitted=date(2026, 6, 1))

                await conn.execute(procurement_acts.insert(), data.acts)
                await conn.execute(act_links.insert(), data.links)
                await conn.execute(data_quality_issues.insert().values(
                    id=uuid.uuid4(), source_record_id=source_id, object_type="procurement_act",
                    object_id=flagged_payment, issue_code="TEST_BLOCKED", severity="ERROR", status="OPEN",
                ))

                await conn.execute(sa.text("REFRESH MATERIALIZED VIEW cycle_time_metrics"))
                await conn.execute(sa.text("REFRESH MATERIALIZED VIEW renewal_signals"))

                rows = (await conn.execute(sa.text(
                    "SELECT * FROM cycle_time_metrics WHERE process_id = ANY(:ids)"
                ), {"ids": [framework, plain, request_only]})).mappings().all()
                by_process = {row["process_id"]: row for row in rows}
                assert len(rows) == 3, "one row per purchase, however many lots, contracts and payments"
                assert dict(by_process[framework]) == {
                    "process_id": framework,
                    "request_to_notice_days": 10,         # first request 1 Jan -> notice 11 Jan
                    "notice_to_award_days": 30,           # -> first strong award 10 Feb (the weak 15 Jan one is ignored)
                    "award_to_contract_days": 15,         # -> first contract 25 Feb
                    "contract_to_first_payment_days": 30,  # -> first eligible payment 27 Mar (the flagged 1 Mar one is ignored)
                }
                assert dict(by_process[plain]) == {
                    "process_id": plain, "request_to_notice_days": 10, "notice_to_award_days": 20,
                    "award_to_contract_days": 10, "contract_to_first_payment_days": None,
                }
                assert dict(by_process[request_only]) == {
                    "process_id": request_only, "request_to_notice_days": None, "notice_to_award_days": None,
                    "award_to_contract_days": None, "contract_to_first_payment_days": None,
                }

                renewals = (await conn.execute(sa.text(
                    "SELECT * FROM renewal_signals WHERE process_id = :id"
                ), {"id": framework})).mappings().all()
                assert len(renewals) == 6
                for renewal in renewals:
                    # Each purchase counts once: (45 + 30) / 2. The old view had 50
                    # framework rows (2 requests x 25 contract-payment pairs), so it
                    # gave (50 * 45 + 30) / 51, about 44.7.
                    assert float(renewal["avg_lead_time_days"]) == pytest.approx(37.5)
                    assert renewal["days_to_end"] == 30
                    assert renewal["renewal_watch_active"] is True

                unique = (await conn.execute(sa.text(
                    "SELECT indexdef FROM pg_indexes WHERE tablename = 'cycle_time_metrics' "
                    "AND indexname = 'ux_cycle_time_metrics_process'"
                ))).scalar_one()
                assert unique.startswith("CREATE UNIQUE INDEX")
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()
