#!/usr/bin/env python3
"""Queue ΚΗΜΔΗΣ adamChain lookups for acts that are not yet in a process.

A bulk crawl run with ``--no-adam-chain`` stores records fast but leaves them
ungrouped. This command queues one ``KHMDHS_ADAMCHAIN`` enrichment job per
ungrouped act (idempotent per ΑΔΑΜ); ``scripts/drain_enrichments.py`` then
resolves them at the shared ΚΗΜΔΗΣ rate limit. The drain fires no alerts.

    python scripts/enqueue_adamchain_jobs.py --dry-run
    python scripts/enqueue_adamchain_jobs.py --limit 50000
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from services.ingestion.enrichment_queue import enqueue_enrichment  # noqa: E402

PROVIDER = "KHMDHS_ADAMCHAIN"
_SELECT = sa.text(
    """
    SELECT a.id, a.source_record_id, i.value_normalized AS adam
    FROM procurement_acts a
    JOIN source_records s ON s.id = a.source_record_id
    JOIN act_identifiers i ON i.act_id = a.id AND i.scheme = 'ADAM'
    WHERE a.is_current
      AND a.process_id IS NULL
      AND s.source_system = 'KHMDHS'
      AND s.resource_type <> 'adamChain'
      AND (CAST(:after AS uuid) IS NULL OR a.id > CAST(:after AS uuid))
      AND NOT EXISTS (
          SELECT 1 FROM enrichment_jobs j
          WHERE j.provider = :provider AND j.idempotency_key = i.value_normalized
            AND j.status IN ('QUEUED', 'RUNNING', 'SUCCEEDED')
      )
    ORDER BY a.id
    LIMIT :batch
    """
)


def _to_asyncpg_url(database_url: str) -> str:
    if database_url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + database_url[len("postgresql://") :]
    return database_url


async def run(args: argparse.Namespace) -> int:
    engine = create_async_engine(_to_asyncpg_url(args.database_url))
    queued = 0
    after = None
    try:
        async with engine.connect() as conn:
            while args.limit is None or queued < args.limit:
                batch = args.batch_size if args.limit is None else min(args.batch_size, args.limit - queued)
                rows = (await conn.execute(_SELECT, {"after": after, "batch": batch, "provider": PROVIDER})).all()
                if not rows:
                    break
                for row in rows:
                    if not args.dry_run:
                        await enqueue_enrichment(
                            conn, provider=PROVIDER, idempotency_key=row.adam, payload={"adam": row.adam},
                            object_type="procurement_act", object_id=row.id, source_record_id=row.source_record_id,
                        )
                    queued += 1
                after = rows[-1].id
                if args.dry_run:
                    await conn.rollback()
                else:
                    await conn.commit()
    finally:
        await engine.dispose()
    return queued


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--limit", type=int)
    parser.add_argument("--batch-size", type=int, default=500)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url or $DATABASE_URL is required")
    count = asyncio.run(run(args))
    print(f"{'would queue' if args.dry_run else 'queued'} {count} {PROVIDER} jobs")


if __name__ == "__main__":
    main()
