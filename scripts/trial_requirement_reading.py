"""Read the participation terms of some tenders with the AI model (a trial).

For each process it reads the downloaded documents with
services/intelligence/requirement_reader.py, compares the terms with the
workspace's company (the ΑΦΜ in its profile) and prints one JSON line with
the terms, how many quotes were found on their page, and the tokens used.
Nothing is written to the database.

    python scripts/trial_requirement_reading.py --tenant-id <uuid> --process-id <uuid> [--process-id ...]
    PROCESS_IDS=a,b,c python scripts/trial_requirement_reading.py --tenant-id <uuid>

Needs PROCINTEL_LLM_API_KEY, PROCINTEL_LLM_MODEL and PROCINTEL_LLM_ENDPOINT.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
import uuid
from datetime import date
from pathlib import Path

import httpx
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.intelligence.requirement_reader import read_requirements  # noqa: E402

_OWN_IDS = sa.text(
    """
    SELECT ARRAY(SELECT DISTINCT identifier.entity_id::TEXT FROM entity_identifiers identifier
                 WHERE identifier.scheme = 'AFM' AND identifier.value_normalized = profile.company_afm
                   AND identifier.is_current) AS own_ids
    FROM business_profiles profile WHERE profile.tenant_id = CAST(:tenant_id AS UUID)
    """
)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--tenant-id", type=uuid.UUID, required=True)
    parser.add_argument("--process-id", type=uuid.UUID, action="append", default=[])
    parser.add_argument("--reasoning-effort", default="low")
    args = parser.parse_args()
    process_ids = args.process_id + [
        uuid.UUID(value) for value in os.environ.get("PROCESS_IDS", "").split(",") if value.strip()
    ]
    if not args.database_url or not process_ids:
        parser.error("a database URL and at least one process id are required")
    engine = create_async_engine(args.database_url.replace("postgresql://", "postgresql+asyncpg://", 1))
    async with engine.connect() as conn, httpx.AsyncClient(timeout=300) as client:
        own_ids = (await conn.execute(_OWN_IDS, {"tenant_id": str(args.tenant_id)})).scalar() or []
        for process_id in process_ids:
            title = (await conn.execute(
                sa.text("SELECT title FROM procurement_processes WHERE id = :id"), {"id": process_id},
            )).scalar()
            started = time.monotonic()
            try:
                result = await read_requirements(
                    conn, client, process_id=process_id, title=title, own_ids=list(own_ids), today=date.today(),
                    reasoning_effort=args.reasoning_effort or None,
                )
                record = {**result.as_dict(), "title": title}
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                detail = exc.response.text[:300] if isinstance(exc, httpx.HTTPStatusError) else str(exc)[:300]
                record = {"process_id": str(process_id), "title": title, "status": "FAILED",
                          "error": f"{type(exc).__name__}: {detail}"}
            record["seconds"] = round(time.monotonic() - started, 1)
            print(json.dumps(record, ensure_ascii=False, default=str), flush=True)
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
