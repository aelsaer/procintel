"""Measure which relationship traces tell what the newcomer odds do not.

The sample is the verdict backtest's (backtests/odds.py): the same awards, the
same seed. Each award is judged as of its date: the verdict for a fitting
company new to the buyer, the odds score, what happened (did a newcomer win;
did the usual supplier keep it), and the traces between the buyer and its
usual supplier in the field (services/analytics/relationship_traces.py). The
usual supplier is the W-01 incumbent the verdict already names.

Half of the sample (Outcome.is_check) is never used to fit anything; every
figure the report gives is measured on that half. For each trace:

* alone: how well it orders tenders by "a newcomer did not win" (AUC; 0.5 is
  chance, the odds score is the yardstick);
* with the score: does a model of score + trace beat the score alone;
* as a rule: on tenders the current two rules (SAME_WINNER,
  CLOSED_TO_NEWCOMERS) let through, does a threshold set on the other half
  find tenders where newcomers win as rarely as where those rules say Skip.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import sys
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from services.analytics.backtests import odds as backtest
from services.analytics.bid_signals import COMPETITIVE_GROUP, COMPUTABLE, DIRECT_GROUP
from services.analytics.odds import LOCKED_BELOW
from services.analytics.relationship_traces import load_traces

CURRENT_RULES = ("SAME_WINNER", "CLOSED_TO_NEWCOMERS")
FEATURES = (
    "supplier_dependency_pct", "buyer_share_pct", "home_pct", "supplier_class_buyers", "single_bid_pct",
    "direct_to_supplier_pct", "split_awards", "amended_up_pct", "supplier_amended_up_pct", "cancelled_pct",
    "cancelled_before_supplier_win",
)
MIN_RULE_TENDERS = 30
RULE_STEPS = 20  # thresholds tried: every 5th percentile


@dataclass(frozen=True)
class Record:
    process_id: str
    procedures: str
    is_check: bool
    history_months: int
    verdict: str
    rule: str
    score: float | None
    newcomer_won: bool
    incumbent_known: bool
    incumbent_kept: bool
    features: dict[str, float | None] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Record:
        return cls(**{key: data[key] for key in cls.__dataclass_fields__})


async def _record(engine: AsyncEngine, row: Any, sample: backtest.Sample) -> Record | None:
    async with engine.connect() as conn:
        found = await backtest.evaluate(conn, row, sample)
        if found is None:
            return None
        outcome, signals = found
        incumbent = next(
            (s.value.get("supplier_id") for s in signals.signals if s.code == "W-01" and s.status == COMPUTABLE), None
        )
        traces = await load_traces(
            conn, buyer_id=row.buyer_entity_id, supplier_id=uuid.UUID(incumbent) if incumbent else None,
            cpv4=row.cpv_prefix_4, since=signals.new_since or signals.period_from, as_of=row.awarded_on,
            exclude_process=row.process_id,
        )
    return Record(
        process_id=str(outcome.process_id), procedures=outcome.procedures, is_check=outcome.is_check,
        history_months=outcome.history_months, verdict=outcome.verdict, rule=outcome.rule, score=outcome.score,
        newcomer_won=outcome.newcomer_won, incumbent_known=outcome.incumbent_known,
        incumbent_kept=outcome.incumbent_kept, features=traces.features(),
    )


async def collect(
    engine: AsyncEngine, sample: backtest.Sample, *, skip: set[str] = frozenset(),
    on_record: Callable[[Record], None] | None = None, log: Callable[[str], None] | None = None,
) -> list[Record]:
    """Records for the sample's awards, except those in `skip` (already measured)."""
    rows = [row for row in await backtest.chosen(engine, sample) if str(row.process_id) not in skip]
    slots, done = asyncio.Semaphore(backtest.CONNECTIONS), 0

    async def one(row: Any) -> Record | None:
        nonlocal done
        async with slots:
            record = await _record(engine, row, sample)
        done += 1
        if record is not None and on_record is not None:
            on_record(record)
        if log and done % 250 == 0:
            log(f"{sample.procedures}: measured {done}/{len(rows)}")
        return record

    return [record for record in await asyncio.gather(*map(one, rows)) if record is not None]


# --- statistics (no numpy in the image) ----------------------------------------


def auc(values: Sequence[float], positive: Sequence[bool]) -> float | None:
    """The chance a positive case has a higher value than a negative one (ties: half)."""
    pairs = sorted(zip(values, positive))
    positives = sum(positive)
    negatives = len(pairs) - positives
    if not positives or not negatives:
        return None
    rank_sum, index = 0.0, 0
    while index < len(pairs):
        end = index
        while end + 1 < len(pairs) and pairs[end + 1][0] == pairs[index][0]:
            end += 1
        average_rank = (index + end) / 2 + 1
        rank_sum += average_rank * sum(1 for _, label in pairs[index:end + 1] if label)
        index = end + 1
    return round((rank_sum - positives * (positives + 1) / 2) / (positives * negatives), 4)


def _solve(matrix: list[list[float]], vector: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting."""
    size = len(vector)
    rows = [matrix[i][:] + [vector[i]] for i in range(size)]
    for col in range(size):
        pivot = max(range(col, size), key=lambda r: abs(rows[r][col]))
        rows[col], rows[pivot] = rows[pivot], rows[col]
        if abs(rows[col][col]) < 1e-12:
            continue
        for r in range(col + 1, size):
            factor = rows[r][col] / rows[col][col]
            if factor:
                for c in range(col, size + 1):
                    rows[r][c] -= factor * rows[col][c]
    result = [0.0] * size
    for r in range(size - 1, -1, -1):
        if abs(rows[r][r]) < 1e-12:
            continue
        result[r] = (rows[r][size] - sum(rows[r][c] * result[c] for c in range(r + 1, size))) / rows[r][r]
    return result


def _sigmoid(value: float) -> float:
    if value >= 0:
        return 1 / (1 + math.exp(-value))
    exp = math.exp(value)
    return exp / (1 + exp)


def fit_logistic(rows: Sequence[Sequence[float]], labels: Sequence[bool], *, l2: float = 1.0) -> list[float]:
    """Logistic regression by Newton's method; weight 0 is the intercept (not penalised)."""
    width = len(rows[0]) + 1
    weights = [0.0] * width
    data = [[1.0, *row] for row in rows]
    for _ in range(50):
        gradient = [l2 * w if i else 0.0 for i, w in enumerate(weights)]
        hessian = [[(l2 if i == j and i else 0.0) for j in range(width)] for i in range(width)]
        for x, label in zip(data, labels):
            p = _sigmoid(sum(w * v for w, v in zip(weights, x)))
            error, curve = p - float(label), p * (1 - p)
            for i in range(width):
                gradient[i] += error * x[i]
                xi = curve * x[i]
                if xi:
                    for j in range(i, width):
                        hessian[i][j] += xi * x[j]
        for i in range(width):
            for j in range(i):
                hessian[i][j] = hessian[j][i]
        step = _solve(hessian, gradient)
        weights = [w - s for w, s in zip(weights, step)]
        if max(abs(s) for s in step) < 1e-7:
            break
    return weights


def predict(weights: Sequence[float], row: Sequence[float]) -> float:
    return _sigmoid(weights[0] + sum(w * v for w, v in zip(weights[1:], row)))


def log_loss(probabilities: Sequence[float], labels: Sequence[bool]) -> float:
    eps = 1e-9
    return round(-sum(
        math.log(max(p, eps)) if label else math.log(max(1 - p, eps)) for p, label in zip(probabilities, labels)
    ) / len(labels), 5)


@dataclass(frozen=True)
class Encoder:
    """Standardises each column on the fit half; a missing value becomes 0 plus a flag."""
    columns: tuple[str, ...]
    means: tuple[float, ...]
    scales: tuple[float, ...]

    @classmethod
    def fit(cls, columns: Sequence[str], records: Sequence[dict[str, float | None]]) -> Encoder:
        means, scales = [], []
        for column in columns:
            values = [r[column] for r in records if r.get(column) is not None]
            mean = sum(values) / len(values) if values else 0.0
            spread = math.sqrt(sum((v - mean) ** 2 for v in values) / len(values)) if values else 0.0
            means.append(mean)
            scales.append(spread or 1.0)
        return cls(tuple(columns), tuple(means), tuple(scales))

    def row(self, record: dict[str, float | None]) -> list[float]:
        encoded: list[float] = []
        for column, mean, scale in zip(self.columns, self.means, self.scales):
            value = record.get(column)
            encoded.append(0.0 if value is None else (value - mean) / scale)
            if column != "score":
                encoded.append(1.0 if value is None else 0.0)
        return encoded


def _pct(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def _closed(record: Record) -> bool:
    """What the traces should predict: the tender went to a supplier the buyer already knew."""
    return not record.newcomer_won


def _model(fit: list[Record], check: list[Record], columns: Sequence[str]) -> dict[str, Any]:
    def values(record: Record) -> dict[str, float | None]:
        return {"score": record.score, **record.features}

    encoder = Encoder.fit(columns, [values(r) for r in fit])
    weights = fit_logistic([encoder.row(values(r)) for r in fit], [_closed(r) for r in fit])
    probabilities = [predict(weights, encoder.row(values(r))) for r in check]
    labels = [_closed(r) for r in check]
    return {"auc": auc(probabilities, labels), "log_loss": log_loss(probabilities, labels)}


def _thresholds(values: list[float]) -> list[float]:
    ordered = sorted(values)
    return sorted({ordered[min(len(ordered) - 1, len(ordered) * step // RULE_STEPS)] for step in range(1, RULE_STEPS)})


def _flag(record: Record, name: str, threshold: float, high: bool) -> bool:
    value = record.features.get(name)
    return value is not None and (value >= threshold if high else value <= threshold)


def _rule_summary(records: list[Record], flagged: list[Record]) -> dict[str, Any]:
    return {
        "flagged": len(flagged),
        "flagged_pct": _pct(len(flagged), len(records)),
        "newcomer_won_pct": _pct(sum(r.newcomer_won for r in flagged), len(flagged)),
        "newcomer_wins_lost": sum(r.newcomer_won for r in flagged),
    }


def trace_as_rule(fit: list[Record], check: list[Record], name: str, *, high: bool) -> dict[str, Any] | None:
    """The widest threshold, set on the fit half, under which newcomers won less
    than LOCKED_BELOW %, among tenders the current rules let through; then the check half."""
    open_fit = [r for r in fit if r.rule not in CURRENT_RULES]
    open_check = [r for r in check if r.rule not in CURRENT_RULES]
    present = [r.features[name] for r in open_fit if r.features.get(name) is not None]
    if len(present) < MIN_RULE_TENDERS:
        return None
    best: tuple[float, list[Record]] | None = None
    for threshold in _thresholds(present):
        flagged = [r for r in open_fit if _flag(r, name, threshold, high)]
        if len(flagged) < MIN_RULE_TENDERS or 100 * sum(r.newcomer_won for r in flagged) / len(flagged) >= LOCKED_BELOW:
            continue
        if best is None or len(flagged) > len(best[1]):
            best = (threshold, flagged)
    if best is None:
        return None
    threshold, flagged_fit = best
    return {
        "when": f"{'>=' if high else '<='} {threshold:g}",
        "fit": _rule_summary(open_fit, flagged_fit),
        "check": _rule_summary(open_check, [r for r in open_check if _flag(r, name, threshold, high)]),
    }


def _bins(fit: list[Record], check: list[Record], name: str) -> list[dict[str, Any]]:
    present = sorted(r.features[name] for r in fit if r.features.get(name) is not None)
    if len(present) < 8:
        return []
    edges = sorted({present[len(present) * q // 4] for q in (1, 2, 3)})
    bounds = [-math.inf, *edges, math.inf]
    result = []
    for low, high in zip(bounds, bounds[1:]):
        inside = [r for r in check if r.features.get(name) is not None and low <= r.features[name] < high]
        known = [r for r in inside if r.incumbent_known]
        result.append({
            "from": None if low == -math.inf else low, "below": None if high == math.inf else high,
            "tenders": len(inside), "newcomer_won_pct": _pct(sum(r.newcomer_won for r in inside), len(inside)),
            "incumbent_kept_pct": _pct(sum(r.incumbent_kept for r in known), len(known)),
        })
    missing = [r for r in check if r.features.get(name) is None]
    result.append({"missing": True, "tenders": len(missing),
                   "newcomer_won_pct": _pct(sum(r.newcomer_won for r in missing), len(missing))})
    return result


def report(records: Iterable[Record]) -> dict[str, Any]:
    """Every figure measured on the check half; see the module docstring."""
    by_group: dict[str, list[Record]] = {}
    for record in records:
        by_group.setdefault(record.procedures, []).append(record)
    result: dict[str, Any] = {}
    for procedures, items in sorted(by_group.items()):
        scored = [r for r in items if r.score is not None]
        fit = [r for r in scored if not r.is_check]
        check = [r for r in scored if r.is_check]
        if not fit or not check:
            continue
        closed = [_closed(r) for r in check]
        flagged = [r for r in check if r.rule in CURRENT_RULES]
        baseline = _model(fit, check, ["score"])
        group: dict[str, Any] = {
            "tenders": len(items), "scored": len(scored), "fit": len(fit), "check": len(check),
            "newcomer_won_pct": _pct(sum(r.newcomer_won for r in check), len(check)),
            "current_rules": {
                **_rule_summary(check, flagged),
                "closed_caught_pct": _pct(sum(_closed(r) for r in flagged), sum(closed)),
            },
            "score": {"auc": auc([-(r.score or 0) for r in check], closed), **baseline},
            "traces": {},
        }
        for name in FEATURES:
            present = [r for r in check if r.features.get(name) is not None]
            alone = auc([r.features[name] for r in present], [_closed(r) for r in present]) if present else None
            fit_alone = auc(
                [r.features[name] for r in fit if r.features.get(name) is not None],
                [_closed(r) for r in fit if r.features.get(name) is not None],
            )
            with_score = _model(fit, check, ["score", name])
            known = [r for r in present if r.incumbent_known]
            group["traces"][name] = {
                "coverage_pct": _pct(len(present), len(check)),
                "auc_alone": alone,
                "auc_score_same_tenders": auc([-(r.score or 0) for r in present], [_closed(r) for r in present])
                if present else None,
                "auc_incumbent_kept": auc([r.features[name] for r in known], [r.incumbent_kept for r in known])
                if known else None,
                "with_score": {
                    **with_score,
                    "auc_gain": None if with_score["auc"] is None or baseline["auc"] is None
                    else round(with_score["auc"] - baseline["auc"], 4),
                    "log_loss_gain": round(baseline["log_loss"] - with_score["log_loss"], 5),
                },
                "bins": _bins(fit, check, name),
                "as_rule": trace_as_rule(fit, check, name, high=fit_alone is None or fit_alone >= 0.5),
            }
        everything = _model(fit, check, ["score", *FEATURES])
        group["all_traces_with_score"] = {
            **everything,
            "auc_gain": None if everything["auc"] is None or baseline["auc"] is None
            else round(everything["auc"] - baseline["auc"], 4),
            "log_loss_gain": round(baseline["log_loss"] - everything["log_loss"], 5),
        }
        result[procedures] = group
    return result


def summary_lines(found: dict[str, Any]) -> list[str]:
    lines = []
    for procedures, group in found.items():
        rules = group["current_rules"]
        lines += [
            f"== {procedures}: {group['scored']} scored ({group['check']} in the check half), "
            f"newcomer won {group['newcomer_won_pct']}%",
            f"   current two rules: Skip {rules['flagged']} ({rules['flagged_pct']}%), newcomer won "
            f"{rules['newcomer_won_pct']}% of those, catch {rules['closed_caught_pct']}% of tenders a known "
            f"supplier won",
            f"   odds score: AUC {group['score']['auc']}; all traces + score: AUC "
            f"{group['all_traces_with_score']['auc']} (gain {group['all_traces_with_score']['auc_gain']})",
        ]
        for name, trace in group["traces"].items():
            rule = trace["as_rule"]
            rule_text = (
                f"rule {rule['when']}: check flags {rule['check']['flagged']}, newcomer won "
                f"{rule['check']['newcomer_won_pct']}%" if rule else "no rule under the Skip line"
            )
            lines.append(
                f"   {name:31s} cover {trace['coverage_pct']}%  alone {trace['auc_alone']} "
                f"(score on same {trace['auc_score_same_tenders']})  +score gain {trace['with_score']['auc_gain']}"
                f"  | {rule_text}"
            )
    return lines


# --- command line ----------------------------------------------------------------


def _read(path: Path) -> list[Record]:
    if not path.exists():
        return []
    return [Record.from_dict(json.loads(line)) for line in path.read_text().splitlines() if line.strip()]


async def _run(args: argparse.Namespace) -> None:
    if not args.report_only:
        engine = backtest.read_only_engine(args.database_url.replace("postgresql://", "postgresql+asyncpg://", 1))
        done = {record.process_id for record in _read(args.records)}
        try:
            with args.records.open("a") as out:
                def write(record: Record) -> None:
                    out.write(json.dumps(asdict(record), ensure_ascii=False) + "\n")
                    out.flush()

                for procedures in (COMPETITIVE_GROUP, DIRECT_GROUP):
                    sample = backtest.Sample(since=args.since, until=args.until, procedures=procedures,
                                             limit=args.limit, seed=args.seed)
                    await collect(engine, sample, skip=done, on_record=write,
                                  log=lambda line: print(line, file=sys.stderr, flush=True))
        finally:
            await engine.dispose()
    found = report(_read(args.records))
    if args.report:
        args.report.write_text(json.dumps(found, ensure_ascii=False, indent=2))
    print("\n".join(summary_lines(found)))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--since", type=date.fromisoformat, required=True)
    parser.add_argument("--until", type=date.fromisoformat, required=True)
    parser.add_argument("--limit", type=int, default=2500, help="awards per procedures group")
    parser.add_argument("--seed", default=backtest.Sample.seed)
    parser.add_argument("--records", type=Path, required=True, help="JSON lines; measured awards are kept and skipped")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--report-only", action="store_true", help="only summarise the records already measured")
    args = parser.parse_args()
    if not args.report_only and not args.database_url:
        parser.error("--database-url or $DATABASE_URL is required")
    asyncio.run(_run(args))


if __name__ == "__main__":
    main()
