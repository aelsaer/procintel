"""process_rollups: one row of bid-intelligence facts per process (DATA-04)."""

from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from packages.domain.tables import (
    act_cpv_codes,
    act_locations,
    act_parties,
    entities,
    procurement_acts,
    procurement_processes,
    source_records,
)
from services.analytics.refresh import sync_process_primary_cpv

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


def _async_url() -> str:
    assert DATABASE_URL
    return DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)


async def test_rollup_combines_the_lifecycle_and_ignores_placeholders():
    engine = create_async_engine(_async_url())
    process_id, buyer_id, supplier_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    acts = {name: uuid.uuid4() for name in ("request", "notice", "award", "contract", "pay1", "pay2", "placeholder")}
    sources = {name: uuid.uuid4() for name in acts}
    cpv = f"30{uuid.uuid4().int % 1_000_000:06d}-5"
    try:
        async with engine.begin() as conn:
            await conn.execute(source_records.insert(), [
                {
                    # Placeholders are empty ΚΗΜΔΗΣ adamChain acts, as in production.
                    "id": sources[name], "source_system": "KHMDHS" if name == "placeholder" else "TEST",
                    "resource_type": "adamChain" if name == "placeholder" else "contract",
                    "source_native_id": str(acts[name]), "content_sha256": uuid.uuid4().hex,
                    "payload_uri": f"test://{acts[name]}", "fetched_at": datetime.now(timezone.utc),
                    "parse_status": "PARSED",
                }
                for name in acts
            ])
            await conn.execute(entities.insert(), [
                {"id": buyer_id, "entity_type": "PUBLIC_BODY", "canonical_name": "Rollup buyer", "normalized_name": "rollup buyer"},
                {"id": supplier_id, "entity_type": "COMPANY", "canonical_name": "Rollup supplier", "normalized_name": "rollup supplier"},
            ])
            await conn.execute(procurement_processes.insert().values(
                id=process_id, public_id=f"rollup-{process_id}", title="Rollup test", buyer_entity_id=buyer_id,
            ))
            rows = [
                ("request", "REQUEST", {"submission_date": date(2026, 2, 1), "amount_net": Decimal("90000")}),
                ("notice", "NOTICE", {
                    "publication_date": date(2026, 3, 1), "submission_date": date(2026, 3, 1),
                    "submission_deadline": datetime(2026, 3, 21, 8, 0, tzinfo=timezone.utc),
                    "amount_net": Decimal("100000"), "procedure_type": "Ανοικτή",
                }),
                ("award", "AWARD", {"submission_date": date(2026, 4, 10), "amount_net": Decimal("88000")}),
                ("contract", "CONTRACT", {
                    "submission_date": date(2026, 4, 20), "amount_net": Decimal("88000"),
                    "source_details": {"max_bids_submitted": 4},
                }),
                ("pay1", "PAYMENT", {"submission_date": date(2026, 6, 19), "amount_net": Decimal("44000")}),
                ("pay2", "PAYMENT", {"submission_date": date(2026, 7, 30), "amount_net": Decimal("44000")}),
                ("placeholder", "CONTRACT", {}),
            ]
            for name, act_type, values in rows:
                await conn.execute(procurement_acts.insert().values(
                    id=acts[name], process_id=process_id, act_type=act_type,
                    source_record_id=sources[name], **values,
                ))
            await conn.execute(act_cpv_codes.insert(), [
                {"act_id": acts["notice"], "cpv_code": cpv, "is_primary": True, "source_record_id": sources["notice"]},
                {"act_id": acts["award"], "cpv_code": "45000000-7", "is_primary": True, "source_record_id": sources["award"]},
            ])
            await conn.execute(act_locations.insert().values(
                id=uuid.uuid4(), act_id=acts["notice"], nuts_code="EL431", place_text="Heraklion",
                source_record_id=sources["notice"],
            ))
            await conn.execute(act_parties.insert(), [
                {"id": uuid.uuid4(), "act_id": acts[name], "entity_id": supplier_id, "party_role": "SUPPLIER",
                 "source_record_id": sources[name]}
                for name in ("award", "contract")
            ])
            await conn.execute(sa.text("REFRESH MATERIALIZED VIEW process_rollups"))
            row = (await conn.execute(
                sa.text("SELECT * FROM process_rollups WHERE process_id = :id"), {"id": process_id},
            )).mappings().one()

            assert row["primary_cpv_code"] == cpv  # the notice's CPV outranks the award's
            assert row["cpv_prefix_4"] == cpv[:4]
            assert sorted(row["cpv_codes"]) == sorted([cpv, "45000000-7"])
            assert row["nuts_code"] == "EL431"
            assert row["procedure_type"] == "Ανοικτή"
            assert row["submission_window_days"] == 20
            assert row["estimated_value_net"] == Decimal("100000")  # notice before request
            assert row["awarded_value_net"] == Decimal("88000")
            assert row["award_discount_ratio"] == Decimal("0.1200")
            assert row["supplier_entity_ids"] == [supplier_id]
            assert row["supplier_count"] == 1
            assert row["max_bids_submitted"] == 4
            assert row["paid_value_net"] == Decimal("88000")
            assert row["days_contract_to_first_payment"] == 60
            assert (row["contract_count"], row["payment_count"]) == (1, 2)  # placeholder excluded
            # The award names one winner, so its whole value is credited to it.
            assert row["valued_total_net"] == Decimal("88000")
            assert row["allocated_supplier_ids"] == [supplier_id]
            assert row["allocated_values_net"] == [Decimal("88000")]

            assert await sync_process_primary_cpv(conn) >= 1
            synced = (await conn.execute(
                sa.select(procurement_processes.c.primary_cpv_code).where(procurement_processes.c.id == process_id)
            )).scalar_one()
            assert synced == cpv

            for table in (act_parties, act_locations, act_cpv_codes):
                await conn.execute(table.delete().where(table.c.act_id.in_(list(acts.values()))))
            await conn.execute(procurement_acts.delete().where(procurement_acts.c.id.in_(list(acts.values()))))
            await conn.execute(procurement_processes.delete().where(procurement_processes.c.id == process_id))
            await conn.execute(entities.delete().where(entities.c.id.in_([buyer_id, supplier_id])))
            await conn.execute(source_records.delete().where(source_records.c.id.in_(list(sources.values()))))
            await conn.execute(sa.text("REFRESH MATERIALIZED VIEW process_rollups"))
    finally:
        await engine.dispose()
