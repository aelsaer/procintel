#!/usr/bin/env python3
"""Backtest the bid-or-skip verdict against what happened, and calibrate it.

For a reproducible sample of awarded processes, compute the signals as of each
award date (only earlier awards are visible) and compare with the outcome:

* newcomer won: no actual winner had an earlier award from that buyer in the
  months the signals looked at;
* incumbent kept it: the W-01 incumbent is among the actual winners.

The verdict is judged for a company whose profile fits, that meets the
requirements and is new to the buyer. Newcomers should win clearly more often
where it says GO than where it says SKIP. Numbers are base rates over the
sample, not promises about any single tender.

`--calibrate` writes services/analytics/odds_calibration.json: half of the
sample sets the score bands, the other half checks them, and both are kept in
the file. Tenders and direct awards are calibrated separately. Run it again
whenever the loaded history becomes deeper; entries for other depths stay.

    python scripts/backtest_bid_signals.py --since 2026-11-15 --limit 2500
    python scripts/backtest_bid_signals.py --since 2026-11-15 --limit 2500 --calibrate
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from services.analytics.bid_signals import (  # noqa: E402
    COMPETITIVE_GROUP,
    COMPUTABLE,
    DEFAULT_MIN_HISTORY_MONTHS,
    DEFAULT_MIN_SAMPLE,
    DIRECT_GROUP,
    compute_bid_signals,
    procedure_group,
)
from services.analytics.odds import CALIBRATION_PATH, calibrate, odds_score  # noqa: E402
from services.product.verdict import TenderFacts, decide  # noqa: E402

_SAMPLE = sa.text(
    """
    SELECT process_id, buyer_entity_id, supplier_entity_ids, procedure_type,
           COALESCE(first_award_on, first_contract_on) AS awarded_on
    FROM process_rollups
    WHERE supplier_count > 0 AND buyer_entity_id IS NOT NULL AND cpv_prefix_4 IS NOT NULL
      AND procedure_type IS NOT NULL
      AND COALESCE(first_award_on, first_contract_on) BETWEEN :since AND :until
    ORDER BY md5(process_id::text || :seed)
    """
)
_PRIOR_WINNERS = sa.text(
    """
    SELECT DISTINCT supplier_id
    FROM process_rollups, unnest(supplier_entity_ids) AS supplier_id
    WHERE buyer_entity_id = :buyer AND COALESCE(first_award_on, first_contract_on) < :as_of
      AND COALESCE(first_award_on, first_contract_on) >= :new_since
    """
)
CONNECTIONS = 5
# The reader the verdict is for: right field, requirements met, no deadline issue.
_FITTING_NEWCOMER = TenderFacts(
    now=datetime.now(timezone.utc), field_match=True,
    requirements=({"mandatory": True, "status": "MET", "requirement_type": "OTHER", "title": ""},),
)


@dataclass(frozen=True)
class Outcome:
    process_id: uuid.UUID
    procedures: str
    history_months: int
    winnability: str
    verdict: str
    rule: str
    score: float | None
    newcomer_won: bool
    incumbent_known: bool
    incumbent_kept: bool

    @property
    def is_check(self) -> bool:
        """Half of the sample, chosen by id, is never used to set the bands."""
        return hashlib.md5(self.process_id.bytes, usedforsecurity=False).digest()[0] % 2 == 1


def _to_asyncpg_url(database_url: str) -> str:
    if database_url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + database_url[len("postgresql://") :]
    return database_url


async def _evaluate(engine: AsyncEngine, row: Any, args: argparse.Namespace) -> Outcome | None:
    async with engine.connect() as conn:
        signals = await compute_bid_signals(
            conn, row.process_id, as_of=row.awarded_on, min_sample=args.min_sample,
            min_history_months=args.min_history_months, all_history=args.calibrate,
        )
        if signals is None:
            return None
        prior = {r.supplier_id for r in (await conn.execute(
            _PRIOR_WINNERS, {"buyer": row.buyer_entity_id, "as_of": row.awarded_on,
                             "new_since": signals.new_since or date.min})).all()}
    values = {signal.code: signal.value for signal in signals.signals if signal.status == COMPUTABLE}
    group_rate = values.get("W-03", {}).get("newcomer_rate_pct")
    incumbent = values.get("W-01", {}).get("supplier_id")
    winners = set(row.supplier_entity_ids or ())
    verdict = decide(_FITTING_NEWCOMER, signals)
    return Outcome(
        process_id=row.process_id, procedures=procedure_group(row.procedure_type),
        history_months=signals.history_months, winnability=signals.winnability,
        verdict=verdict.verdict, rule=verdict.decided_by,
        score=None if group_rate is None else odds_score(
            group_rate, values.get("B-07", {}).get("newcomer_rate_pct"), values.get("W-01", {}).get("streak", 0),
        ),
        newcomer_won=not (winners & prior),
        incumbent_known=incumbent is not None,
        incumbent_kept=incumbent is not None and uuid.UUID(incumbent) in winners,
    )


async def collect(args: argparse.Namespace) -> list[Outcome]:
    engine = create_async_engine(
        _to_asyncpg_url(args.database_url), pool_size=CONNECTIONS,
        connect_args={"server_settings": {"default_transaction_read_only": "on", "jit": "off"}},
    )
    try:
        async with engine.connect() as conn:
            rows = (await conn.execute(_SAMPLE, {"since": args.since, "until": args.until, "seed": args.seed})).all()
        sample = [row for row in rows if procedure_group(row.procedure_type) == args.procedures][: args.limit]
        slots, done = asyncio.Semaphore(CONNECTIONS), 0

        async def one(row: Any) -> Outcome | None:
            nonlocal done
            async with slots:
                outcome = await _evaluate(engine, row, args)
            done += 1
            if done % 250 == 0:
                print(f"evaluated {done}/{len(sample)}", file=sys.stderr, flush=True)
            return outcome

        return [outcome for outcome in await asyncio.gather(*map(one, sample)) if outcome is not None]
    finally:
        await engine.dispose()


def summarise(outcomes: list[Outcome], key: str) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[Outcome]] = defaultdict(list)
    for outcome in outcomes:
        groups[getattr(outcome, key)].append(outcome)
    result = {}
    for name, items in sorted(groups.items()):
        known = [item for item in items if item.incumbent_known]
        result[name] = {
            "tenders": len(items),
            "newcomer_won_pct": round(100 * sum(item.newcomer_won for item in items) / len(items), 1),
            "incumbent_known": len(known),
            "incumbent_kept_pct": round(100 * sum(i.incumbent_kept for i in known) / len(known), 1) if known else None,
        }
    return result


def calibration_entry(outcomes: list[Outcome], args: argparse.Namespace) -> dict[str, Any]:
    scored = [outcome for outcome in outcomes if outcome.score is not None]
    if not scored:
        raise SystemExit("no tender in the sample has a score; load more history first")
    bands = calibrate([(outcome.score, outcome.newcomer_won) for outcome in scored if not outcome.is_check])
    lower = 0.0
    for band in bands:
        check = [o for o in scored if o.is_check and lower <= o.score < band["below"]]
        band["check_tenders"] = len(check)
        band["check_newcomer_pct"] = (
            round(100 * sum(o.newcomer_won for o in check) / len(check), 1) if check else None
        )
        lower = band["below"]
    return {
        "procedures": args.procedures,
        "min_history_months": min(outcome.history_months for outcome in scored),
        "max_history_months": max(outcome.history_months for outcome in scored),
        "awarded_from": args.since.isoformat(), "awarded_until": args.until.isoformat(),
        "computed_on": date.today().isoformat(), "seed": args.seed, "bands": bands,
    }


def save_calibration(entry: dict[str, Any], path: Path = CALIBRATION_PATH) -> None:
    entries = json.loads(path.read_text(encoding="utf-8"))["entries"] if path.exists() else []
    same = (entry["procedures"], entry["min_history_months"])
    entries = [e for e in entries if (e["procedures"], e["min_history_months"]) != same] + [entry]
    entries.sort(key=lambda e: (e["procedures"], e["min_history_months"]))
    path.write_text(json.dumps({"entries": entries}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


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
    parser.add_argument("--calibrate", action="store_true", help=f"write {CALIBRATION_PATH.name}")
    parser.add_argument("--report-path", type=Path)
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url or $DATABASE_URL is required")
    outcomes = asyncio.run(collect(args))
    report: dict[str, Any] = {
        "since": args.since.isoformat(), "until": args.until.isoformat(), "seed": args.seed,
        "procedures": args.procedures, "tenders": len(outcomes),
        "markets": summarise(outcomes, "winnability"),
        "verdicts": summarise(outcomes, "verdict"),
        "rules": summarise(outcomes, "rule"),
    }
    if args.calibrate:
        report["calibration"] = calibration_entry(outcomes, args)
        save_calibration(report["calibration"])
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.report_path:
        args.report_path.write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
