"""What happens after a buyer publishes a request for funds?

The measurement is services/analytics/backtests/direct_award.py; the nightly
cycle repeats it every week on a period that moves with the data
(services/analytics/recalibrate.py). This script runs it for a period given
by hand:

    python scripts/backtest_direct_award.py --since 2026-04-01 --until 2026-06-30
    python scripts/backtest_direct_award.py ... --write   # store it; the app uses it from then on

The period must end FOLLOW_DAYS before the last contract loaded.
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
from services.analytics.backtests.direct_award import calibration  # noqa: E402


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--since", type=date.fromisoformat, required=True, help="first request date")
    parser.add_argument("--until", type=date.fromisoformat, required=True, help="last request date")
    parser.add_argument("--history-from", type=date.fromisoformat, default=date(2025, 7, 1),
                        help="first contract date loaded; a supplier is new if it had none with the buyer since")
    parser.add_argument("--write", action="store_true", help="store it in analytics_calibrations")
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url or $DATABASE_URL is required")
    engine = create_async_engine(args.database_url.replace("postgresql://", "postgresql+asyncpg://", 1))
    try:
        async with engine.connect() as conn:
            data = await calibration(conn, args.since, args.until, args.history_from)
        print(json.dumps(data["bands"], ensure_ascii=False, indent=2))
        if args.write:
            async with engine.begin() as conn:
                await calibrations.save(conn, "direct_award", data, period_from=args.since, period_to=args.until)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
