#!/usr/bin/env python3
"""Backtest the bid-or-skip verdict against what happened, and calibrate it.

The backtest is services/analytics/backtests/odds.py: for a reproducible
sample of awarded processes it computes the signals as of each award date and
compares them with the outcome (did a newcomer win; did the incumbent keep
it). The nightly cycle repeats the calibration every month on the last six
months (services/analytics/recalibrate.py). This script runs it for a period
given by hand and prints how each verdict and rule did:

    python scripts/backtest_bid_signals.py --since 2026-11-15 --limit 2500
    python scripts/backtest_bid_signals.py --since 2026-11-15 --limit 2500 --calibrate

`--calibrate` stores the new score bands in analytics_calibrations (entries
for other depths of history stay); the app uses them from then on. Tenders and
direct awards are calibrated separately (--procedures).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import create_async_engine

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from services.analytics import calibrations  # noqa: E402
from services.analytics.backtests.odds import (  # noqa: E402
    Sample,
    calibration_entry,
    collect,
    merge_entries,
    read_only_engine,
    summarise,
)
from services.analytics.bid_signals import (  # noqa: E402
    COMPETITIVE_GROUP,
    DEFAULT_MIN_HISTORY_MONTHS,
    DEFAULT_MIN_SAMPLE,
    DIRECT_GROUP,
)


def _url(database_url: str) -> str:
    return database_url.replace("postgresql://", "postgresql+asyncpg://", 1)


async def run(args: argparse.Namespace) -> dict[str, Any]:
    sample = Sample(
        since=args.since, until=args.until, procedures=args.procedures, limit=args.limit, seed=args.seed,
        min_sample=args.min_sample, min_history_months=args.min_history_months, all_history=args.calibrate,
    )
    engine = read_only_engine(_url(args.database_url))
    try:
        outcomes = await collect(engine, sample, log=lambda line: print(line, file=sys.stderr, flush=True))
    finally:
        await engine.dispose()
    report: dict[str, Any] = {
        "since": args.since.isoformat(), "until": args.until.isoformat(), "seed": args.seed,
        "procedures": args.procedures, "tenders": len(outcomes),
        "markets": summarise(outcomes, "winnability"),
        "verdicts": summarise(outcomes, "verdict"),
        "rules": summarise(outcomes, "rule"),
    }
    if args.calibrate:
        report["calibration"] = calibration_entry(outcomes, sample)
        writer = create_async_engine(_url(args.database_url))
        try:
            async with writer.begin() as conn:
                await calibrations.refresh_if_stale(conn, max_age=0)
                entries = (calibrations.current("odds") or {}).get("entries") or []
                await calibrations.save(conn, "odds", {"entries": merge_entries(entries, report["calibration"])},
                                        period_from=args.since, period_to=args.until)
        finally:
            await writer.dispose()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--since", type=date.fromisoformat, default=date(2026, 1, 1))
    parser.add_argument("--until", type=date.fromisoformat, default=date.today())
    parser.add_argument("--limit", type=int, default=1000)
    parser.add_argument("--seed", default="procintel-backtest")
    parser.add_argument("--procedures", choices=[COMPETITIVE_GROUP, DIRECT_GROUP], default=COMPETITIVE_GROUP)
    parser.add_argument("--min-sample", type=int, default=DEFAULT_MIN_SAMPLE)
    parser.add_argument("--min-history-months", type=int, default=DEFAULT_MIN_HISTORY_MONTHS)
    parser.add_argument("--calibrate", action="store_true", help="store the score bands in analytics_calibrations")
    parser.add_argument("--report-path", type=Path)
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url or $DATABASE_URL is required")
    report = asyncio.run(run(args))
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.report_path:
        args.report_path.write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
