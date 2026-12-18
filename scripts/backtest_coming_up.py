"""How often does a buyer sign a similar contract again a year later?

"What is coming next" can only promise what past contracts show. For every
contract signed in an anchor period, this script checks whether the same buyer
signed another contract in the same CPV class (first four digits) at a similar
value (half to double) in three windows of about two months:

    year    335-395 days later (around the anniversary)
    before  275-334 days later (the two months before it)
    half    150-210 days later (half a year later)

The anniversary window is only a signal if it beats the other two. The script
also counts how often the year-later contract went to the same supplier.

    python scripts/backtest_coming_up.py --since 2025-07-01 --until 2025-11-15
    python scripts/backtest_coming_up.py ... --write   # update the calibration file

The anchor period must end 395 days before the last contract loaded.
"""

from __future__ import annotations

import argparse
import asyncio
import bisect
import json
import os
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.analytics.coming_up import (  # noqa: E402
    CALIBRATION_PATH,
    MAX_TERM_DAYS,
    WINDOWS,
    contract_kind,
    term_band,
)
from services.analytics.quality_gate import eligible_act_sql  # noqa: E402

_CONTRACTS = sa.text(
    f"""
    SELECT a.id, a.process_id, a.submission_date AS signed_on, a.end_date,
           a.amount_net, a.source_details->>'contract_type' AS contract_type,
           cpv.cpv_class, buyer.entity_id AS buyer_id, suppliers.ids AS supplier_ids
    FROM procurement_acts a
    JOIN LATERAL (
        SELECT LEFT(code.cpv_code, 4) AS cpv_class FROM act_cpv_codes code
        WHERE code.act_id = a.id AND code.is_primary ORDER BY code.cpv_code LIMIT 1
    ) cpv ON TRUE
    JOIN LATERAL (
        SELECT party.entity_id FROM act_parties party
        WHERE party.act_id = a.id AND party.party_role IN ('BUYER', 'CONTRACTING_AUTHORITY')
        ORDER BY party.entity_id LIMIT 1
    ) buyer ON TRUE
    LEFT JOIN LATERAL (
        SELECT ARRAY_AGG(DISTINCT party.entity_id) AS ids FROM act_parties party
        WHERE party.act_id = a.id AND party.party_role IN ('SUPPLIER', 'CONTRACTOR')
    ) suppliers ON TRUE
    WHERE a.act_type = 'CONTRACT' AND {eligible_act_sql("a")}
      AND a.submission_date BETWEEN :since AND :data_end
      AND a.amount_net > 0
    """
)


@dataclass(frozen=True)
class Contract:
    process_id: object
    signed_on: date
    end_date: date | None
    amount: Decimal
    kind: str
    supplier_ids: frozenset


def _similar(anchor: Contract, other: Contract) -> bool:
    return other.process_id != anchor.process_id and anchor.amount / 2 <= other.amount <= anchor.amount * 2


async def _load(database_url: str, since: date, data_end: date) -> dict[tuple, list[Contract]]:
    engine = create_async_engine(database_url, connect_args={"server_settings": {"default_transaction_read_only": "on"}})
    by_buyer_class: dict[tuple, list[Contract]] = defaultdict(list)
    async with engine.connect() as conn:
        result = await conn.stream(_CONTRACTS, {"since": since, "data_end": data_end})
        async for row in result:
            by_buyer_class[(row.buyer_id, row.cpv_class)].append(Contract(
                process_id=row.process_id, signed_on=row.signed_on, end_date=row.end_date,
                amount=Decimal(row.amount_net), kind=contract_kind(row.contract_type),
                supplier_ids=frozenset(row.supplier_ids or ()),
            ))
    await engine.dispose()
    for contracts in by_buyer_class.values():
        contracts.sort(key=lambda contract: contract.signed_on)
    return by_buyer_class


def _matches(contracts: list[Contract], days: list[int], anchor: Contract, low: int, high: int) -> list[Contract]:
    start = bisect.bisect_left(days, anchor.signed_on.toordinal() + low)
    stop = bisect.bisect_right(days, anchor.signed_on.toordinal() + high)
    return [other for other in contracts[start:stop] if _similar(anchor, other)]


def measure(by_buyer_class: dict[tuple, list[Contract]], since: date, until: date) -> dict[str, dict]:
    counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for contracts in by_buyer_class.values():
        days = [contract.signed_on.toordinal() for contract in contracts]
        for anchor in contracts:
            if not since <= anchor.signed_on <= until:
                continue
            if anchor.end_date is not None and (anchor.end_date - anchor.signed_on).days > MAX_TERM_DAYS:
                continue
            group = counts[f"{anchor.kind}/{term_band(anchor.signed_on, anchor.end_date)}"]
            group["contracts"] += 1
            for window, (low, high) in WINDOWS.items():
                found = _matches(contracts, days, anchor, low, high)
                group[window] += bool(found)
                if window == "year" and any(anchor.supplier_ids & other.supplier_ids for other in found):
                    group["same_supplier"] += 1
    report = {}
    for kind, group in sorted(counts.items()):
        n = group["contracts"]
        report[kind] = {
            "contracts": n,
            **{f"{window}_pct": round(100 * group[window] / n, 1) for window in WINDOWS},
            "same_supplier_pct_of_year": round(100 * group["same_supplier"] / group["year"], 1) if group["year"] else None,
        }
    return report


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--since", type=date.fromisoformat, required=True, help="first anchor signing date")
    parser.add_argument("--until", type=date.fromisoformat, required=True, help="last anchor signing date")
    parser.add_argument("--write", action="store_true", help=f"write {CALIBRATION_PATH.name}")
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url or $DATABASE_URL is required")
    url = args.database_url.replace("postgresql://", "postgresql+asyncpg://", 1)
    data_end = date.fromordinal(args.until.toordinal() + WINDOWS["year"][1])
    by_buyer_class = await _load(url, args.since, data_end)
    report = measure(by_buyer_class, args.since, args.until)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.write:
        CALIBRATION_PATH.write_text(json.dumps({
            "anchors": {"since": args.since.isoformat(), "until": args.until.isoformat()},
            "made_at": datetime.now(timezone.utc).date().isoformat(),
            "kinds": report,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
