"""Backtest the bid-or-skip verdict against what happened, and calibrate the odds.

For a reproducible sample of awarded processes, compute the signals as of each
award date (only earlier awards are visible) and compare with the outcome:

* newcomer won: no actual winner had an earlier award from that buyer in the
  months the signals looked at;
* incumbent kept it: the W-01 incumbent is among the actual winners.

The verdict is judged for a company whose profile fits, that meets the
requirements and is new to the buyer. Half of the sample sets the score bands
of services/analytics/odds.py, the other half checks them; both are kept.
Tenders and direct awards are calibrated separately. When the sample holds
enough tenders where the buyer awards this kind of work for the first time,
those and the rest get bands of their own too (`first_purchase_bands`,
`bought_before_bands`); `bands` always covers them all.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from services.analytics.bid_signals import (
    COMPETITIVE_GROUP,
    BidSignals,
    COMPUTABLE,
    DEFAULT_MIN_HISTORY_MONTHS,
    DEFAULT_MIN_SAMPLE,
    compute_bid_signals,
    procedure_group,
)
from services.analytics.odds import FULL_HISTORY_MONTHS, MIN_BIN_TENDERS, calibrate, odds_score
from services.product.verdict import TenderFacts, decide

_SAMPLE = sa.text(
    """
    SELECT process_id, buyer_entity_id, supplier_entity_ids, procedure_type, cpv_prefix_4,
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
    first_purchase: bool = False

    @property
    def is_check(self) -> bool:
        """Half of the sample, chosen by id, is never used to set the bands."""
        return hashlib.md5(self.process_id.bytes, usedforsecurity=False).digest()[0] % 2 == 1


@dataclass(frozen=True)
class Sample:
    """Which awards to look at, and how to compute their signals."""
    since: date
    until: date
    procedures: str = COMPETITIVE_GROUP
    limit: int = 1000
    seed: str = "procintel-backtest"
    min_sample: int = DEFAULT_MIN_SAMPLE
    min_history_months: int = DEFAULT_MIN_HISTORY_MONTHS
    all_history: bool = True   # to calibrate: every loaded month, not only the calibrated ones


async def evaluate(conn: AsyncConnection, row: Any, sample: Sample) -> tuple[Outcome, BidSignals] | None:
    """The verdict for a fitting newcomer as of the award date, what happened, and the signals."""
    signals = await compute_bid_signals(
        conn, row.process_id, as_of=row.awarded_on, min_sample=sample.min_sample,
        min_history_months=sample.min_history_months, all_history=sample.all_history,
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
    outcome = Outcome(
        process_id=row.process_id, procedures=procedure_group(row.procedure_type),
        history_months=signals.history_months, winnability=signals.winnability,
        verdict=verdict.verdict, rule=verdict.decided_by,
        score=None if group_rate is None else odds_score(
            group_rate, values.get("B-07", {}).get("newcomer_rate_pct"), values.get("W-01", {}).get("streak", 0),
        ),
        newcomer_won=not (winners & prior),
        incumbent_known=incumbent is not None,
        incumbent_kept=incumbent is not None and uuid.UUID(incumbent) in winners,
        first_purchase=signals.first_purchase,
    )
    return outcome, signals


async def _evaluate(engine: AsyncEngine, row: Any, sample: Sample) -> Outcome | None:
    async with engine.connect() as conn:
        found = await evaluate(conn, row, sample)
    return found[0] if found else None


def read_only_engine(url: str | URL) -> AsyncEngine:
    """An engine of its own, read-only, with one connection per parallel tender."""
    return create_async_engine(
        url, pool_size=CONNECTIONS,
        connect_args={"server_settings": {"default_transaction_read_only": "on", "jit": "off"}},
    )


async def chosen(engine: AsyncEngine, sample: Sample) -> list[Any]:
    """The sample's awards, always the same ones for the same seed and data."""
    async with engine.connect() as conn:
        rows = (await conn.execute(_SAMPLE, {"since": sample.since, "until": sample.until, "seed": sample.seed})).all()
    return [row for row in rows if procedure_group(row.procedure_type) == sample.procedures][: sample.limit]


async def collect(engine: AsyncEngine, sample: Sample, *, log: Callable[[str], None] | None = None) -> list[Outcome]:
    chosen_rows = await chosen(engine, sample)
    slots, done = asyncio.Semaphore(CONNECTIONS), 0

    async def one(row: Any) -> Outcome | None:
        nonlocal done
        async with slots:
            outcome = await _evaluate(engine, row, sample)
        done += 1
        if log and done % 250 == 0:
            log(f"evaluated {done}/{len(chosen_rows)}")
        return outcome

    return [outcome for outcome in await asyncio.gather(*map(one, chosen_rows)) if outcome is not None]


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


class NotEnoughHistory(RuntimeError):
    pass


def checked_bands(scored: list[Outcome]) -> list[dict[str, Any]]:
    """Bands set on the fit half, with what happened in each on the check half."""
    bands = calibrate([(outcome.score, outcome.newcomer_won) for outcome in scored if not outcome.is_check])
    lower = 0.0
    for band in bands:
        check = [o for o in scored if o.is_check and lower <= o.score < band["below"]]
        band["check_tenders"] = len(check)
        band["check_newcomer_pct"] = (
            round(100 * sum(o.newcomer_won for o in check) / len(check), 1) if check else None
        )
        lower = band["below"]
    return bands


def calibration_entry(outcomes: list[Outcome], sample: Sample) -> dict[str, Any]:
    scored = [outcome for outcome in outcomes if outcome.score is not None]
    if not scored:
        raise NotEnoughHistory("no tender in the sample has a score; load more history first")
    bands = checked_bands(scored)
    first = [outcome for outcome in scored if outcome.first_purchase]
    extra = {}
    if sum(not outcome.is_check for outcome in first) >= MIN_BIN_TENDERS:
        extra = {
            "first_purchase_bands": checked_bands(first),
            "bought_before_bands": checked_bands([outcome for outcome in scored if not outcome.first_purchase]),
        }
    return {
        "procedures": sample.procedures,
        "min_history_months": min(outcome.history_months for outcome in scored),
        "max_history_months": max(outcome.history_months for outcome in scored),
        "awarded_from": sample.since.isoformat(), "awarded_until": sample.until.isoformat(),
        "computed_on": date.today().isoformat(), "seed": sample.seed, "tenders": len(scored), "bands": bands,
        **extra,
        # How the verdict did on the same sample: newcomer wins where it said
        # Go, Consider or Skip, and how often the company a rule named won again.
        "verdicts": summarise(outcomes, "verdict"),
        "rules": summarise(outcomes, "rule"),
    }


def merge_entries(entries: list[dict[str, Any]] | tuple[dict[str, Any], ...], entry: dict[str, Any]) -> list[dict[str, Any]]:
    """The calibration's entries with `entry` in place of the one it updates.

    An entry made on less than a year of history is valid only at its own
    depth, so it replaces only one of the same depth. One made on a year or
    more holds for any depth from a year on (services/analytics/odds.py), so it
    replaces every such entry of its procedures and is filed under a year."""
    entry = dict(entry)
    if entry["min_history_months"] >= FULL_HISTORY_MONTHS:
        entry["sampled_history_months"] = [entry["min_history_months"], entry["max_history_months"]]
        entry["min_history_months"] = FULL_HISTORY_MONTHS
        replaced = lambda e: e["procedures"] == entry["procedures"] and e["min_history_months"] >= FULL_HISTORY_MONTHS  # noqa: E731
    else:
        replaced = lambda e: (e["procedures"], e["min_history_months"]) == (entry["procedures"], entry["min_history_months"])  # noqa: E731
    kept = [e for e in entries if not replaced(e)] + [entry]
    return sorted(kept, key=lambda e: (e["procedures"], e["min_history_months"]))
