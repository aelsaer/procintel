#!/usr/bin/env python3
"""Classify retained framework agreements and call-offs from source payloads."""

from __future__ import annotations

import argparse
import asyncio
import os

from sqlalchemy.ext.asyncio import create_async_engine

from services.intelligence.frameworks import (
    backfill_framework_classifications,
    refresh_framework_memberships,
)


def _async_url(value: str) -> str:
    return value.replace("postgresql://", "postgresql+asyncpg://", 1)


async def run(database_url: str, raw_root: str, batch_size: int) -> None:
    engine = create_async_engine(_async_url(database_url), pool_pre_ping=True)
    try:
        async with engine.begin() as conn:
            counts = await backfill_framework_classifications(
                conn,
                raw_root=raw_root,
                batch_size=batch_size,
            )
            memberships = await refresh_framework_memberships(conn)
        print(f"framework classifications: {counts}")
        print(f"framework memberships: upserted={memberships}")
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--raw-root", default=os.environ.get("RAW_STORE_ROOT", "./raw"))
    parser.add_argument("--batch-size", type=int, default=2_000)
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url or $DATABASE_URL is required")
    if args.batch_size <= 0:
        parser.error("--batch-size must be positive")
    asyncio.run(run(args.database_url, args.raw_root, args.batch_size))


if __name__ == "__main__":
    main()
