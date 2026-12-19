"""When a buyer requests something it bought before, who gets it?

For every request published in a period whose amount falls in a direct-award
band (services/analytics/direct_award.py), this script follows its process for
FOLLOW_DAYS days. For those signed as a direct award it looks for the buyer's
most similar earlier contract (services/analytics/repeat_purchase.py) and
measures, per CPV division of the request and overall:

    cases             direct awards that repeat an earlier contract
    same_supplier_pct of those, given to a supplier of the earlier contract
    new_supplier_pct  of those, given to a supplier with no contract or award
                      from the buyer since --history-from
    others_new_pct    for comparison: the same share for direct awards that
                      repeat nothing

and, for framework call-offs, how many there were and who got them.

    python scripts/backtest_repeat_purchase.py --since 2026-07-01 --until 2026-08-15
    python scripts/backtest_repeat_purchase.py ... --write   # update the calibration file

The period must end FOLLOW_DAYS before the last contract loaded, and start at
least a year after --history-from, so that a yearly renewal finds last year's
contract.
"""

from __future__ import annotations

import argparse
import asyncio
import bisect
import json
import os
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.analytics.bid_signals import procedure_category  # noqa: E402
from services.analytics.direct_award import FOLLOW_DAYS, amount_band, direct_bands  # noqa: E402
from services.analytics.quality_gate import eligible_act_sql  # noqa: E402
from services.analytics.repeat_purchase import (  # noqa: E402
    CALIBRATION_PATH,
    MIN_CASES,
    SIMILAR_FROM,
    EarlierContract,
    find_repeat,
    is_framework_call_off,
    title_words,
)

_REQUESTS = sa.text(
    f"""
    SELECT DISTINCT ON (a.process_id) a.process_id, a.submission_date AS requested_on, a.amount_net, a.title,
           process.buyer_entity_id AS buyer_id,
           (SELECT MIN(LEFT(code.cpv_code, 2)) FROM act_cpv_codes code
             WHERE code.act_id = a.id AND code.is_primary) AS division
    FROM procurement_acts a
    JOIN procurement_processes process ON process.id = a.process_id
    WHERE a.act_type = 'REQUEST' AND {eligible_act_sql("a")}
      AND a.submission_date BETWEEN :since AND :until
    ORDER BY a.process_id, a.submission_date, a.id
    """
)

# Contracts and awards since --history-from: the outcome of each request, the
# earlier contracts it may repeat, and who already supplied each buyer.
_STEPS = sa.text(
    f"""
    SELECT a.process_id, a.act_type, a.submission_date AS happened_on, a.procedure_type, a.title,
           process.buyer_entity_id AS buyer_id,
           (SELECT ARRAY_AGG(DISTINCT party.entity_id) FROM act_parties party
             WHERE party.act_id = a.id AND party.party_role IN ('SUPPLIER', 'CONTRACTOR')) AS supplier_ids
    FROM procurement_acts a
    JOIN procurement_processes process ON process.id = a.process_id
    WHERE a.act_type IN ('AWARD', 'CONTRACT') AND {eligible_act_sql("a")}
      AND a.submission_date BETWEEN :history_from AND :data_end
    """
)


@dataclass
class Tally:
    direct: int = 0
    cases: int = 0
    same: int = 0
    new: int = 0
    others: int = 0
    others_new: int = 0


def _pct(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 1) if whole else None


async def _load(url: str, since: date, until: date, history_from: date):
    engine = create_async_engine(url, connect_args={"server_settings": {"default_transaction_read_only": "on"}})
    contracts: dict = defaultdict(list)    # process -> [(day, procedure, suppliers)]
    earlier: dict = defaultdict(list)      # buyer -> [EarlierContract]
    supplied: dict = defaultdict(list)     # (buyer, supplier) -> sorted day ordinals
    async with engine.connect() as conn:
        requests = (await conn.execute(_REQUESTS, {"since": since, "until": until})).all()
        wanted = {row.process_id for row in requests}
        result = await conn.stream(_STEPS, {"history_from": history_from, "data_end": until + timedelta(days=FOLLOW_DAYS)})
        async for row in result:
            suppliers = frozenset(str(s) for s in row.supplier_ids or () if s != row.buyer_id)
            if row.buyer_id is None or not suppliers:
                continue
            for supplier in suppliers:
                supplied[(row.buyer_id, supplier)].append(row.happened_on.toordinal())
            if row.act_type != "CONTRACT":
                continue
            if row.process_id in wanted:
                contracts[row.process_id].append((row.happened_on, row.procedure_type, suppliers))
            earlier[row.buyer_id].append(EarlierContract(
                process_id=str(row.process_id), signed_on=row.happened_on, title=row.title,
                words=title_words(row.title), supplier_ids=suppliers,
            ))
    await engine.dispose()
    for days in supplied.values():
        days.sort()
    return requests, contracts, earlier, supplied


def measure(requests, contracts, earlier, supplied, *, similar_from: float = SIMILAR_FROM) -> dict:
    bands = direct_bands()
    tallies: dict[str, Tally] = defaultdict(Tally)
    call_offs = Counter()
    for request in requests:
        if amount_band(request.amount_net) not in bands or request.buyer_id is None:
            continue
        last_day = request.requested_on + timedelta(days=FOLLOW_DAYS)
        contract = next((
            item for item in sorted(contracts.get(request.process_id, ()), key=lambda item: item[0])
            if request.requested_on <= item[0] <= last_day
        ), None)
        call_off = is_framework_call_off(request.title)
        if call_off:
            call_offs["requests"] += 1
            if contract is not None:
                call_offs["signed"] += 1
                call_offs[procedure_category(contract[1]) or "UNKNOWN"] += 1
        if contract is None or procedure_category(contract[1]) != "DIRECT":
            continue
        winners = contract[2]
        new = not any(
            bisect.bisect_left(supplied.get((request.buyer_id, supplier), ()), request.requested_on.toordinal()) > 0
            for supplier in winners
        )
        if call_off:
            call_offs["new_supplier"] += new
            continue
        repeat = find_repeat(
            request.title, earlier.get(request.buyer_id, ()), before=request.requested_on,
            process_id=str(request.process_id), similar_from=similar_from,
        )
        for scope in ("overall", request.division or "??"):
            tally = tallies[scope]
            tally.direct += 1
            if repeat is None:
                tally.others += 1
                tally.others_new += new
            else:
                tally.cases += 1
                tally.same += bool(winners & set(repeat.supplier_ids))
                tally.new += new

    def report(tally: Tally) -> dict:
        return {
            "direct_awards": tally.direct,
            "cases": tally.cases,
            "repeat_pct": _pct(tally.cases, tally.direct),
            "same_supplier_pct": _pct(tally.same, tally.cases),
            "new_supplier_pct": _pct(tally.new, tally.cases),
            "others_new_pct": _pct(tally.others_new, tally.others),
        }

    divisions = {
        scope: report(tally) for scope, tally in sorted(tallies.items())
        if scope not in ("overall", "??") and tally.cases >= MIN_CASES
    }
    return {
        "overall": report(tallies["overall"]),
        "divisions": divisions,
        "call_offs": {
            **dict(call_offs),
            "new_supplier_pct": _pct(call_offs["new_supplier"], call_offs["DIRECT"]),
        },
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--since", type=date.fromisoformat, required=True, help="first request date")
    parser.add_argument("--until", type=date.fromisoformat, required=True, help="last request date")
    parser.add_argument("--history-from", type=date.fromisoformat, default=date(2025, 7, 1),
                        help="first contract date loaded; a supplier is new if it had none with the buyer since")
    parser.add_argument("--similar-from", type=float, action="append",
                        help="try other similarity cut-offs (repeatable); the file always uses the module's")
    parser.add_argument("--write", action="store_true", help=f"write {CALIBRATION_PATH.name}")
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url or $DATABASE_URL is required")
    url = args.database_url.replace("postgresql://", "postgresql+asyncpg://", 1)
    loaded = await _load(url, args.since, args.until, args.history_from)
    for cut in args.similar_from or ():
        trial = measure(*loaded, similar_from=cut)
        print(f"similar_from={cut}: overall {json.dumps(trial['overall'])}")
        for division in ("72", "48"):
            if division in trial["divisions"]:
                print(f"   {division}: {json.dumps(trial['divisions'][division])}")
    report = measure(*loaded)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.write:
        CALIBRATION_PATH.write_text(json.dumps({
            "requests": {"since": args.since.isoformat(), "until": args.until.isoformat()},
            "history_from": args.history_from.isoformat(),
            "follow_days": FOLLOW_DAYS,
            "similar_from": SIMILAR_FROM,
            "made_at": datetime.now(timezone.utc).date().isoformat(),
            **report,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
