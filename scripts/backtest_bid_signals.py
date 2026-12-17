#!/usr/bin/env python3
"""Backtest the market label and the bid-or-skip verdict against what happened.

For a reproducible sample of awarded processes, compute the bid signals as of
each award date (only earlier awards are visible) and compare with the real
outcome:

* incumbent kept it: the W-01 incumbent is among the actual winners;
* newcomer won: no actual winner had an earlier award from that buyer.

A useful label shows a high incumbent rate for LOCKED, a high newcomer rate
for OPEN, and CONTESTED in between. The verdict is judged the same way, for a
company whose profile fits, that meets the requirements and is new to the
buyer: newcomers should win clearly more often where it says GO than where it
says SKIP. Numbers are base rates over the sample, not promises about any
single tender.

Only competitive procedures count by default: a direct award is not a race a
newcomer lost. `--all-procedures` includes them.

    python scripts/backtest_bid_signals.py --since 2026-01-01 --limit 1000
    python scripts/backtest_bid_signals.py --report-path backtest.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from services.analytics.bid_signals import (  # noqa: E402
    DEFAULT_MIN_HISTORY_MONTHS,
    DEFAULT_MIN_SAMPLE,
    NON_COMPETITIVE,
    compute_bid_signals,
    procedure_category,
)
from services.product.verdict import TenderFacts, decide  # noqa: E402

_SAMPLE = sa.text(
    """
    SELECT process_id, buyer_entity_id, supplier_entity_ids, procedure_type,
           COALESCE(first_award_on, first_contract_on) AS awarded_on
    FROM process_rollups
    WHERE supplier_count > 0 AND buyer_entity_id IS NOT NULL AND cpv_prefix_4 IS NOT NULL
      AND COALESCE(first_award_on, first_contract_on) >= :since
      AND (CAST(:all_procedures AS boolean) OR procedure_type IS NOT NULL)
    ORDER BY md5(process_id::text || :seed)
    """
)
_PRIOR_WINNERS = sa.text(
    """
    SELECT DISTINCT supplier_id
    FROM process_rollups, unnest(supplier_entity_ids) AS supplier_id
    WHERE buyer_entity_id = :buyer AND COALESCE(first_award_on, first_contract_on) < :as_of
    """
)


# The reader the verdict is for: right field, requirements met, no deadline issue.
_FITTING_NEWCOMER = TenderFacts(
    now=datetime.now(timezone.utc), field_match=True,
    requirements=({"mandatory": True, "status": "MET", "requirement_type": "OTHER", "title": ""},),
)


@dataclass
class BandStats:
    tenders: int = 0
    incumbent_known: int = 0
    incumbent_kept: int = 0
    newcomer_won: int = 0
    examples: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "tenders": self.tenders,
            "incumbent_known": self.incumbent_known,
            "incumbent_kept_pct": round(100 * self.incumbent_kept / self.incumbent_known, 1) if self.incumbent_known else None,
            "newcomer_won_pct": round(100 * self.newcomer_won / self.tenders, 1) if self.tenders else None,
        }


def _to_asyncpg_url(database_url: str) -> str:
    if database_url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + database_url[len("postgresql://") :]
    return database_url


async def run(args: argparse.Namespace) -> dict:
    engine = create_async_engine(_to_asyncpg_url(args.database_url))
    bands: dict[str, BandStats] = defaultdict(BandStats)
    verdicts: dict[str, BandStats] = defaultdict(BandStats)
    rules: dict[str, BandStats] = defaultdict(BandStats)
    try:
        async with engine.connect() as conn:
            rows = (await conn.execute(_SAMPLE, {
                "since": args.since, "seed": args.seed, "all_procedures": args.all_procedures})).all()
            sample = [
                row for row in rows
                if args.all_procedures or procedure_category(row.procedure_type) not in NON_COMPETITIVE
            ][: args.limit]
            for index, row in enumerate(sample, start=1):
                as_of: date = row.awarded_on
                signals = await compute_bid_signals(
                    conn, row.process_id, as_of=as_of, min_sample=args.min_sample,
                    min_history_months=args.min_history_months,
                )
                if signals is None:
                    continue
                winners = set(row.supplier_entity_ids or ())
                prior = {r.supplier_id for r in (await conn.execute(
                    _PRIOR_WINNERS, {"buyer": row.buyer_entity_id, "as_of": as_of})).all()}
                incumbent = next((s.value.get("supplier_id") for s in signals.signals if s.code == "W-01" and s.value), None)
                verdict = decide(_FITTING_NEWCOMER, signals)
                for stats in (
                    bands[signals.winnability], verdicts[verdict.verdict],
                    rules[f"{verdict.verdict} / {verdict.decided_by}"],
                ):
                    stats.tenders += 1
                    if incumbent:
                        stats.incumbent_known += 1
                        stats.incumbent_kept += int(uuid.UUID(incumbent) in winners)
                    stats.newcomer_won += int(not (winners & prior))
                if index % 100 == 0:
                    print(f"evaluated {index}/{len(sample)}", flush=True)
    finally:
        await engine.dispose()
    return {
        "since": args.since.isoformat(),
        "sample": args.limit,
        "seed": args.seed,
        "min_sample": args.min_sample,
        "min_history_months": args.min_history_months,
        "all_procedures": args.all_procedures,
        "bands": {band: stats.as_dict() for band, stats in sorted(bands.items())},
        "verdicts": {name: stats.as_dict() for name, stats in sorted(verdicts.items())},
        "rules": {name: stats.as_dict() for name, stats in sorted(rules.items())},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--since", type=date.fromisoformat, default=date(2026, 1, 1))
    parser.add_argument("--limit", type=int, default=1000)
    parser.add_argument("--seed", default="procintel-backtest")
    parser.add_argument("--min-sample", type=int, default=DEFAULT_MIN_SAMPLE)
    parser.add_argument(
        "--min-history-months", type=int, default=DEFAULT_MIN_HISTORY_MONTHS,
        help="lower only to explore short datasets; verdicts below 12 months are unreliable",
    )
    parser.add_argument("--all-procedures", action="store_true", help="include direct awards and tenders without a stated procedure")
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
