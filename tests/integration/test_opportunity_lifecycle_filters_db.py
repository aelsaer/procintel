from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api.main import app
from packages.domain.tables import procurement_acts, procurement_processes, source_records
from services.analytics.opportunity_scoring import _load_candidates


DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


def _async_url() -> str:
    assert DATABASE_URL
    return DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)


async def test_opportunity_endpoints_exclude_expired_and_completed_processes(monkeypatch):
    tenant_id = uuid.uuid4()
    source_id = uuid.uuid4()
    process_ids = [uuid.uuid4() for _ in range(4)]
    notice_ids = [uuid.uuid4() for _ in range(4)]
    request_ids = [uuid.uuid4() for _ in range(4)]
    award_id = uuid.uuid4()
    token = f"lifecycleprobe{uuid.uuid4().hex[:10]}"
    today = datetime.now(timezone.utc).date()
    yesterday = today - timedelta(days=1)
    now = datetime.now(timezone.utc)
    engine = create_async_engine(_async_url())

    monkeypatch.setenv("PROCINTEL_DEV_AUTH", "true")
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(tenant_id))
    monkeypatch.setenv("PROCINTEL_DEV_EMAIL", f"{token}@example.test")

    try:
        async with engine.begin() as conn:
            await conn.execute(source_records.insert().values(
                id=source_id,
                # Analytics deliberately excludes TEST sources; use a provider
                # fixture in the disposable database guarded by conftest.py.
                source_system="KHMDHS",
                resource_type="OPPORTUNITY_LIFECYCLE",
                source_native_id=token,
                content_sha256=uuid.uuid4().hex * 2,
                payload_uri=f"test://{token}",
                fetched_at=now,
                license_code="TEST",
                attribution_text="Opportunity lifecycle integration fixture",
                parse_status="PARSED",
            ))
            await conn.execute(procurement_processes.insert(), [
                {"id": process_id, "public_id": f"{token}-{index}", "title": f"{token} {index}"}
                for index, process_id in enumerate(process_ids)
            ])
            deadlines = [
                now + timedelta(days=30),
                now - timedelta(days=1),
                now + timedelta(days=30),
                None,
            ]
            await conn.execute(procurement_acts.insert(), [
                {
                    "id": request_id,
                    "process_id": process_id,
                    "act_type": "REQUEST",
                    "title": f"{token} request {index}",
                    "publication_date": yesterday,
                    "source_record_id": source_id,
                }
                for index, (request_id, process_id) in enumerate(zip(request_ids, process_ids, strict=True))
            ])
            await conn.execute(procurement_acts.insert(), [
                {
                    "id": notice_id,
                    "process_id": process_id,
                    "act_type": "NOTICE",
                    "title": f"{token} notice {index}",
                    "publication_date": today,
                    "submission_deadline": deadlines[index],
                    "source_record_id": source_id,
                }
                for index, (notice_id, process_id) in enumerate(zip(notice_ids, process_ids, strict=True))
            ])
            await conn.execute(procurement_acts.insert().values(
                id=award_id,
                process_id=process_ids[2],
                act_type="AWARD",
                title=f"{token} completed award",
                decision_date=today,
                source_record_id=source_id,
            ))

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            tenant_response = await client.get(
                "/v1/intelligence/opportunities",
                params={"q": token, "limit": 20},
            )
            assert tenant_response.status_code == 200
            assert {row["process_id"] for row in tenant_response.json()} == {
                str(process_ids[0]),
                str(process_ids[3]),
            }

            public_response = await client.get(
                "/v1/analytics/opportunities",
                params={"keyword": token, "limit": 20},
            )
            assert public_response.status_code == 200
            assert {row["act_id"] for row in public_response.json()} == {
                str(notice_ids[0]),
                str(notice_ids[3]),
                str(request_ids[0]),
                str(request_ids[3]),
            }

            # The deadline still applies when the notice carrying it is outside
            # the selected publication window; an older request cannot reopen it.
            for endpoint, params, identifier, expected in (
                ("/v1/analytics/opportunities", {"keyword": token}, "act_id", request_ids),
                ("/v1/intelligence/opportunities", {"q": token}, "process_id", process_ids),
            ):
                filtered = await client.get(endpoint, params={
                    **params, "date_to": yesterday.isoformat(), "limit": 20,
                })
                assert filtered.status_code == 200
                rows = filtered.json()
                assert {row[identifier] for row in rows} == {
                    str(expected[0]), str(expected[3]),
                }
                active = next(row for row in rows if row[identifier] == str(expected[0]))
                deadline_field = "deadline" if identifier == "process_id" else "submission_deadline"
                assert datetime.fromisoformat(active[deadline_field]) == deadlines[0]

        # Candidate prefilters must also respect a deadline on a nonmatching
        # notice, otherwise scoring queues expired processes indefinitely.
        async with engine.connect() as conn:
            candidates = await _load_candidates(
                conn, as_of=today, lookback_days=30, include_contracted=False,
                limit=None, candidate_keyword_patterns=[f"{token} request"],
            )
            assert {row.process_id for row in candidates} == {process_ids[0], process_ids[3]}
    finally:
        async with engine.begin() as conn:
            await conn.execute(sa.delete(procurement_acts).where(
                procurement_acts.c.id.in_([*notice_ids, *request_ids, award_id])
            ))
            await conn.execute(sa.delete(procurement_processes).where(
                procurement_processes.c.id.in_(process_ids)
            ))
            await conn.execute(sa.delete(source_records).where(source_records.c.id == source_id))
        await engine.dispose()
