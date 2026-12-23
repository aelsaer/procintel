"""Likely rivals on the tender page: the buyer's suppliers and the CPV market's."""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api.routers.competitors import get_process_competition
from packages.domain.tables import (
    act_cpv_codes,
    act_parties,
    entities,
    procurement_acts,
    procurement_processes,
    source_records,
)

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


async def test_likely_rivals_come_from_the_buyer_and_the_cpv_market() -> None:
    engine = create_async_engine((DATABASE_URL or "").replace("postgresql://", "postgresql+asyncpg://", 1))
    token = uuid.uuid4().hex[:10]
    source = uuid.uuid4()
    today = datetime.now(timezone.utc).date()
    companies = {name: uuid.uuid4() for name in ("buyer", "other buyer", "winner", "both", "buyer only",
                                                 "act cpv", "process cpv", "unrelated")}
    # name: (buyer, process CPV, act CPV or None, supplier, days ago)
    tenders = {
        "target": ("buyer", "14310000", "14310000", "winner", 0),
        "both 1": ("buyer", "14310000", "14310000", "both", 30),
        "both 2": ("buyer", "14310000", "14310000", "both", 60),
        "buyer only": ("buyer", "30200000", "30200000", "buyer only", 1),
        "act cpv": ("other buyer", None, "14320000", "act cpv", 2),
        "process cpv": ("other buyer", "14330000", None, "process cpv", 3),
        "unrelated": ("other buyer", "30200000", "30200000", "unrelated", 1),
    }
    processes = {name: uuid.uuid4() for name in tenders}
    acts = {name: uuid.uuid4() for name in tenders}
    try:
        async with engine.begin() as conn:
            await conn.execute(source_records.insert().values(
                id=source, source_system="KHMDHS", resource_type="COMPETITION", source_native_id=token,
                content_sha256=uuid.uuid4().hex * 2, payload_uri=f"test://{token}",
                fetched_at=datetime.now(timezone.utc), license_code="TEST", attribution_text="Competition fixture",
                parse_status="PARSED",
            ))
            await conn.execute(entities.insert(), [
                {"id": entity_id, "entity_type": "ORGANIZATION" if name.endswith("buyer") else "COMPANY",
                 "canonical_name": f"{name} {token}", "normalized_name": f"{name} {token}"}
                for name, entity_id in companies.items()
            ])
            await conn.execute(procurement_processes.insert(), [
                {"id": processes[name], "public_id": f"{token}-{name}", "title": f"{token} {name}",
                 "buyer_entity_id": companies[buyer], "primary_cpv_code": process_cpv}
                for name, (buyer, process_cpv, _, _, _) in tenders.items()
            ])
            await conn.execute(procurement_acts.insert(), [
                {"id": acts[name], "process_id": processes[name], "act_type": "AWARD", "title": f"{token} {name}",
                 "decision_date": today - timedelta(days=days), "source_record_id": source}
                for name, (_, _, _, _, days) in tenders.items()
            ])
            await conn.execute(act_cpv_codes.insert(), [
                {"act_id": acts[name], "cpv_code": act_cpv}
                for name, (_, _, act_cpv, _, _) in tenders.items() if act_cpv
            ])
            await conn.execute(act_parties.insert(), [
                {"id": uuid.uuid4(), "act_id": acts[name], "entity_id": companies[supplier], "party_role": "SUPPLIER"}
                for name, (_, _, _, supplier, _) in tenders.items()
            ])

        async with engine.connect() as conn:
            result = await get_process_competition(str(processes["target"]), conn=conn)

        assert [item.company_id for item in result.confirmed_participants] == [str(companies["winner"])]
        found = [(item.company_id, item.evidence_label, item.confidence) for item in result.likely_competitors]
        same_buyer, same_market = "προηγούμενος ανάδοχος του ίδιου φορέα", "αναθέσεις στο ίδιο CPV market"
        assert found == [
            (str(companies["both"]), f"{same_buyer} · {same_market}", 0.72),
            (str(companies["buyer only"]), same_buyer, 0.56),
            (str(companies["act cpv"]), same_market, 0.56),
            (str(companies["process cpv"]), same_market, 0.56),
        ]
        assert result.likely_incumbent is not None
        assert result.likely_incumbent.company_id == str(companies["both"])
    finally:
        async with engine.begin() as conn:
            ids = list(acts.values())
            for table in (act_parties, act_cpv_codes):
                await conn.execute(sa.delete(table).where(table.c.act_id.in_(ids)))
            await conn.execute(sa.delete(procurement_acts).where(procurement_acts.c.id.in_(ids)))
            await conn.execute(sa.delete(procurement_processes).where(
                procurement_processes.c.id.in_(list(processes.values()))))
            await conn.execute(sa.delete(entities).where(entities.c.id.in_(list(companies.values()))))
            await conn.execute(sa.delete(source_records).where(source_records.c.id == source))
        await engine.dispose()
