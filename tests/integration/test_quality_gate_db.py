"""The inline quality gate says exactly what the database function says."""

from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timezone

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from packages.domain.tables import procurement_acts, source_records
from services.analytics.quality_gate import eligible_act_sql

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


async def test_inline_gate_matches_the_function_case_by_case() -> None:
    engine = create_async_engine((DATABASE_URL or "").replace("postgresql://", "postgresql+asyncpg://", 1))
    sources = {"notice": uuid.uuid4(), "adamChain": uuid.uuid4()}
    # name: (source, act values, (issue severity, issue status) or None, eligible?)
    cases = {
        "plain": ("notice", {"title": "x"}, None, True),
        "not current": ("notice", {"title": "x", "is_current": False}, None, False),
        "open error": ("notice", {"title": "x"}, ("ERROR", "OPEN"), False),
        "blocking, acknowledged": ("notice", {"title": "x"}, ("BLOCKING", "ACKNOWLEDGED"), False),
        "resolved error": ("notice", {"title": "x"}, ("ERROR", "RESOLVED"), True),
        "warning only": ("notice", {"title": "x"}, ("WARNING", "OPEN"), True),
        "bare stub": ("adamChain", {}, None, False),
        "stub that got a title": ("adamChain", {"title": "x"}, None, True),
        "stub that got a date": ("adamChain", {"end_date": date(2026, 1, 1)}, None, True),
        "empty act of another resource": ("notice", {}, None, True),
    }
    acts = {name: uuid.uuid4() for name in cases}
    try:
        async with engine.connect() as conn:
            transaction = await conn.begin()
            try:
                for resource, source_id in sources.items():
                    await conn.execute(source_records.insert().values(
                        id=source_id, source_system="KHMDHS", resource_type=resource,
                        source_native_id=f"gate-{source_id}", content_sha256=uuid.uuid4().hex * 2,
                        payload_uri="test://gate", fetched_at=datetime.now(timezone.utc), license_code="TEST",
                        attribution_text="Quality gate fixture", parse_status="PARSED",
                    ))
                for name, (resource, values, issue, _) in cases.items():
                    await conn.execute(procurement_acts.insert().values(
                        id=acts[name], act_type="NOTICE", source_record_id=sources[resource], **values,
                    ))
                    if issue:
                        await conn.execute(sa.text(
                            """
                            INSERT INTO data_quality_issues (id, object_type, object_id, issue_code, severity, status)
                            VALUES (gen_random_uuid(), 'PROCUREMENT_ACT', :act, 'TEST_GATE', :severity, :status)
                            """
                        ), {"act": acts[name], "severity": issue[0], "status": issue[1]})
                rows = {row.id: row for row in (await conn.execute(sa.text(
                    f"""
                    SELECT a.id, procintel_act_is_analytics_eligible(a.id) AS by_function,
                           {eligible_act_sql("a")} AS inline
                    FROM procurement_acts a WHERE a.id = ANY(:ids)
                    """
                ), {"ids": list(acts.values())})).all()}
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()
    expected = {name: case[3] for name, case in cases.items()}
    assert {name: rows[act].by_function for name, act in acts.items()} == expected
    assert {name: rows[act].inline for name, act in acts.items()} == expected


def test_gate_only_accepts_a_plain_alias() -> None:
    with pytest.raises(ValueError):
        eligible_act_sql("a; DROP TABLE x")
