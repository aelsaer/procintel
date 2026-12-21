"""How often does a buyer sign a similar contract again a year later?

The measurement is services/analytics/backtests/coming_up.py; the nightly
cycle repeats it every week on a period that moves with the data
(services/analytics/recalibrate.py). This script runs it for a period given
by hand:

    python scripts/backtest_coming_up.py --since 2025-07-01 --until 2025-11-15
    python scripts/backtest_coming_up.py ... --write   # store it; the app uses it from then on

The anchor period must end 395 days before the last contract loaded.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import date
from pathlib import Path

from sqlalchemy.ext.asyncio import create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.analytics import calibrations  # noqa: E402
from services.analytics.backtests.coming_up import calibration  # noqa: E402


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--since", type=date.fromisoformat, required=True, help="first anchor signing date")
    parser.add_argument("--until", type=date.fromisoformat, required=True, help="last anchor signing date")
    parser.add_argument("--write", action="store_true", help="store it in analytics_calibrations")
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url or $DATABASE_URL is required")
    engine = create_async_engine(args.database_url.replace("postgresql://", "postgresql+asyncpg://", 1))
    try:
        async with engine.connect() as conn:
            data = await calibration(conn, args.since, args.until)
        print(json.dumps(data["kinds"], ensure_ascii=False, indent=2))
        if args.write:
            async with engine.begin() as conn:
                await calibrations.save(conn, "coming_up", data, period_from=args.since, period_to=args.until)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
