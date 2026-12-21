"""Measure the country's payment and contract record, buyer by buyer, with
the same method the buyer answer uses (services/analytics/payment_record.py).

The nightly cycle repeats it every week (services/analytics/recalibrate.py).

    python scripts/measure_payment_record.py            # print the figures
    python scripts/measure_payment_record.py --write    # also store them; the app uses them from then on

Read-only unless --write. Takes a while: every buyer with a contract since July 2025.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import date
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.analytics import calibrations  # noqa: E402
from services.analytics.payment_record import CONTRACTS_FROM, measure_country  # noqa: E402


async def run(database_url: str, today: date, write: bool) -> dict:
    engine = create_async_engine(database_url.replace("postgresql://", "postgresql+asyncpg://", 1))
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text("SET TRANSACTION READ ONLY"))
            report = await measure_country(conn, today=today,
                                           log_progress=lambda line: print(line, file=sys.stderr, flush=True))
        if write:
            async with engine.begin() as conn:
                await calibrations.save(conn, "payment_record", report, period_from=CONTRACTS_FROM, period_to=today)
            print("stored in analytics_calibrations", file=sys.stderr)
    finally:
        await engine.dispose()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--today", type=date.fromisoformat, default=date.today())
    parser.add_argument("--write", action="store_true", help="store it in analytics_calibrations")
    args = parser.parse_args()
    if not args.database_url:
        parser.error("DATABASE_URL is not set")
    report = asyncio.run(run(args.database_url, args.today, args.write))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
