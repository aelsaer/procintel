"""What happens after a buyer publishes a request for funds?

For every request published in a period, this script follows its process for
FOLLOW_DAYS days and measures, per net amount band:

    signed            requests followed by a contract
    direct_pct        of those, the share signed as a direct award
    uninvited_pct     of the direct awards, the share with no published invitation
    invite_days_*     for the others, days from the request to the invitation
    days_p25/50/75    days from the request to the direct award
    new_supplier_pct  of the direct awards, the share given to a supplier the
                      buyer had no contract or award with since --history-from

    python scripts/backtest_direct_award.py --since 2026-04-01 --until 2026-06-30
    python scripts/backtest_direct_award.py ... --write   # update the calibration file

The period must end FOLLOW_DAYS before the last contract loaded.
"""

from __future__ import annotations

import argparse
import asyncio
import bisect
import json
import os
import statistics
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.analytics.bid_signals import procedure_category  # noqa: E402
from services.analytics.direct_award import CALIBRATION_PATH, FOLLOW_DAYS, amount_band  # noqa: E402
from services.analytics.quality_gate import eligible_act_sql  # noqa: E402

_REQUESTS = sa.text(
    f"""
    SELECT DISTINCT ON (a.process_id) a.process_id, a.submission_date AS requested_on, a.amount_net,
           process.buyer_entity_id AS buyer_id
    FROM procurement_acts a
    JOIN procurement_processes process ON process.id = a.process_id
    WHERE a.act_type = 'REQUEST' AND {eligible_act_sql("a")}
      AND a.submission_date BETWEEN :since AND :until
    ORDER BY a.process_id, a.submission_date, a.id
    """
)

# Later steps of any process, and every contract or award since --history-from
# (to tell whether a supplier was new to the buyer).
_STEPS = sa.text(
    f"""
    SELECT a.process_id, a.act_type, a.submission_date AS happened_on, a.procedure_type,
           process.buyer_entity_id AS buyer_id, suppliers.ids AS supplier_ids
    FROM procurement_acts a
    JOIN procurement_processes process ON process.id = a.process_id
    LEFT JOIN LATERAL (
        SELECT ARRAY_AGG(DISTINCT party.entity_id) AS ids FROM act_parties party
        WHERE party.act_id = a.id AND party.party_role IN ('SUPPLIER', 'CONTRACTOR')
    ) suppliers ON a.act_type IN ('AWARD', 'CONTRACT')
    WHERE a.act_type IN ('NOTICE', 'TED_NOTICE', 'AWARD', 'CONTRACT') AND {eligible_act_sql("a")}
      AND a.submission_date BETWEEN :history_from AND :data_end
    """
)


@dataclass
class Step:
    act_type: str
    happened_on: date
    procedure: str | None
    suppliers: frozenset


@dataclass
class Band:
    requests: int = 0
    signed: int = 0
    direct: int = 0
    uninvited: int = 0
    days: list[int] = field(default_factory=list)
    invite_days: list[int] = field(default_factory=list)
    new_uninvited: int = 0
    known_uninvited: int = 0
    new_invited: int = 0
    known_invited: int = 0


async def _load(url: str, since: date, until: date, history_from: date) -> tuple[list, dict, dict]:
    engine = create_async_engine(url, connect_args={"server_settings": {"default_transaction_read_only": "on"}})
    data_end = until + timedelta(days=FOLLOW_DAYS)
    requests = []
    steps: dict = defaultdict(list)
    supplied: dict = defaultdict(list)  # (buyer, supplier) -> sorted dates of contracts and awards
    async with engine.connect() as conn:
        requests = (await conn.execute(_REQUESTS, {"since": since, "until": until})).all()
        wanted = {row.process_id for row in requests}
        result = await conn.stream(_STEPS, {"history_from": history_from, "data_end": data_end})
        async for row in result:
            suppliers = frozenset(s for s in row.supplier_ids or () if s != row.buyer_id)
            if row.process_id in wanted and row.happened_on >= since:
                steps[row.process_id].append(Step(row.act_type, row.happened_on, row.procedure_type, suppliers))
            if row.buyer_id is not None:
                for supplier in suppliers:
                    supplied[(row.buyer_id, supplier)].append(row.happened_on.toordinal())
    await engine.dispose()
    for dates in supplied.values():
        dates.sort()
    return requests, steps, supplied


def _known_before(supplied: dict, buyer, suppliers: frozenset, day: date) -> bool:
    for supplier in suppliers:
        dates = supplied.get((buyer, supplier))
        if dates and bisect.bisect_left(dates, day.toordinal()) > 0:
            return True
    return False


def _pct(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def _quartiles(values: list[int]) -> list[float | None]:
    return statistics.quantiles(values, n=4) if len(values) >= 4 else [None, None, None]


def measure(requests: list, steps: dict, supplied: dict) -> dict[str, dict]:
    bands: dict[str, Band] = defaultdict(Band)
    for request in requests:
        label = amount_band(request.amount_net)
        if label is None:
            continue
        band = bands[label]
        band.requests += 1
        later = sorted(steps.get(request.process_id, ()), key=lambda step: step.happened_on)
        last_day = request.requested_on + timedelta(days=FOLLOW_DAYS)
        contract = next((
            step for step in later
            if step.act_type == "CONTRACT" and request.requested_on <= step.happened_on <= last_day
        ), None)
        if contract is None:
            continue
        band.signed += 1
        if procedure_category(contract.procedure) != "DIRECT":
            continue
        band.direct += 1
        band.days.append((contract.happened_on - request.requested_on).days)
        invitation = next((
            step for step in later
            if step.act_type in ("NOTICE", "TED_NOTICE") and step.happened_on <= contract.happened_on
        ), None)
        invited = invitation is not None
        band.uninvited += not invited
        if invited:
            band.invite_days.append(max((invitation.happened_on - request.requested_on).days, 0))
        if not contract.suppliers or request.buyer_id is None:
            continue
        known = _known_before(supplied, request.buyer_id, contract.suppliers, request.requested_on)
        if invited:
            band.known_invited += known
            band.new_invited += not known
        else:
            band.known_uninvited += known
            band.new_uninvited += not known
    report = {}
    for label in sorted(bands, key=lambda text: int(text.split("-")[0].rstrip("+"))):
        band = bands[label]
        quartiles = _quartiles(band.days)
        invite = _quartiles(band.invite_days)
        report[label] = {
            "requests": band.requests,
            "signed": band.signed,
            "signed_pct": _pct(band.signed, band.requests),
            "direct_pct": _pct(band.direct, band.signed),
            "uninvited_pct": _pct(band.uninvited, band.direct),
            "days_p25": round(quartiles[0]) if quartiles[0] is not None else None,
            "days_median": round(quartiles[1]) if quartiles[1] is not None else None,
            "days_p75": round(quartiles[2]) if quartiles[2] is not None else None,
            "invite_days_p25": round(invite[0]) if invite[0] is not None else None,
            "invite_days_median": round(invite[1]) if invite[1] is not None else None,
            "invite_days_p75": round(invite[2]) if invite[2] is not None else None,
            "new_supplier_pct_uninvited": _pct(band.new_uninvited, band.new_uninvited + band.known_uninvited),
            "new_supplier_pct_invited": _pct(band.new_invited, band.new_invited + band.known_invited),
        }
    return report


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--since", type=date.fromisoformat, required=True, help="first request date")
    parser.add_argument("--until", type=date.fromisoformat, required=True, help="last request date")
    parser.add_argument("--history-from", type=date.fromisoformat, default=date(2025, 7, 1),
                        help="first contract date loaded; a supplier is new if it had none with the buyer since")
    parser.add_argument("--write", action="store_true", help=f"write {CALIBRATION_PATH.name}")
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url or $DATABASE_URL is required")
    url = args.database_url.replace("postgresql://", "postgresql+asyncpg://", 1)
    requests, steps, supplied = await _load(url, args.since, args.until, args.history_from)
    report = measure(requests, steps, supplied)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.write:
        CALIBRATION_PATH.write_text(json.dumps({
            "requests": {"since": args.since.isoformat(), "until": args.until.isoformat()},
            "history_from": args.history_from.isoformat(),
            "follow_days": FOLLOW_DAYS,
            "made_at": datetime.now(timezone.utc).date().isoformat(),
            "bands": report,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
