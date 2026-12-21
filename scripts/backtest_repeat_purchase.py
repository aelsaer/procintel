"""When a buyer requests something it bought before, who gets it?

The measurement is services/analytics/backtests/repeat_purchase.py; the
nightly cycle repeats it every week on a period that moves with the data
(services/analytics/recalibrate.py). This script runs it for a period given
by hand, and can try other similarity cut-offs:

    python scripts/backtest_repeat_purchase.py --since 2026-07-01 --until 2026-08-15
    python scripts/backtest_repeat_purchase.py ... --similar-from 0.5 --similar-from 0.7
    python scripts/backtest_repeat_purchase.py ... --write   # store it; the app uses it from then on

The period must end FOLLOW_DAYS before the last contract loaded, and start at
least a year after --history-from, so that a yearly renewal finds last year's
contract.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from sqlalchemy.ext.asyncio import create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.analytics import calibrations  # noqa: E402
from services.analytics.backtests.repeat_purchase import load, measure  # noqa: E402
from services.analytics.direct_award import FOLLOW_DAYS  # noqa: E402
from services.analytics.repeat_purchase import SIMILAR_FROM  # noqa: E402


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--since", type=date.fromisoformat, required=True, help="first request date")
    parser.add_argument("--until", type=date.fromisoformat, required=True, help="last request date")
    parser.add_argument("--history-from", type=date.fromisoformat, default=date(2025, 7, 1),
                        help="first contract date loaded; a supplier is new if it had none with the buyer since")
    parser.add_argument("--similar-from", type=float, action="append",
                        help="try other similarity cut-offs (repeatable); the stored one always uses the module's")
    parser.add_argument("--write", action="store_true", help="store it in analytics_calibrations")
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url or $DATABASE_URL is required")
    engine = create_async_engine(args.database_url.replace("postgresql://", "postgresql+asyncpg://", 1))
    try:
        async with engine.connect() as conn:
            await calibrations.refresh_if_stale(conn, max_age=0)
            loaded = await load(conn, args.since, args.until, args.history_from)
        for cut in args.similar_from or ():
            trial = measure(*loaded, similar_from=cut)
            print(f"similar_from={cut}: overall {json.dumps(trial['overall'])}")
            for division in ("72", "48"):
                if division in trial["divisions"]:
                    print(f"   {division}: {json.dumps(trial['divisions'][division])}")
        report = measure(*loaded)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if args.write:
            data = {
                "requests": {"since": args.since.isoformat(), "until": args.until.isoformat()},
                "history_from": args.history_from.isoformat(), "follow_days": FOLLOW_DAYS,
                "similar_from": SIMILAR_FROM, "made_at": datetime.now(timezone.utc).date().isoformat(), **report,
            }
            async with engine.begin() as conn:
                await calibrations.save(conn, "repeat_purchase", data, period_from=args.since, period_to=args.until)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
