"""What winners of tenders like this one bid: the bid report's comparison group
(signal P-01), turned into euros for this tender's budget, with the buyer's own
record and the past tenders closest in size behind the figures.

The discount of a past tender is how far below its budget it was awarded
(`bid_signals.price_discount`): an award that states exactly the budget is
usually the budget copied, so it is not counted as a price.
"""

from __future__ import annotations

import math
import statistics
import uuid
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from services.analytics.bid_signals import (
    DEFAULT_MIN_SAMPLE,
    GROUP_PROCEDURE_LABELS,
    MIXED_GROUP,
    AwardedProcess,
    _awarded,
    compute_bid_signals,
    procedure_group,
    quantiles,
)
from services.analytics.market_scope import PLAUSIBLE_AMOUNT

# The buyer's own record is shown from this many priced tenders: fewer is an anecdote.
BUYER_MIN_SAMPLE = 3


def _discounts(items: list[AwardedProcess]) -> list[float]:
    return [float(item.discount) * 100 for item in items
            if item.discount is not None and Decimal("-1") < item.discount < Decimal("1")]


def summarize(items: list[AwardedProcess], *, min_sample: int = DEFAULT_MIN_SAMPLE) -> dict[str, Any]:
    """Discounts (%), award values and bids of a set of awarded tenders, when there are enough."""
    discounts = _discounts(items)
    values = [float(item.value_net) for item in items
              if item.value_net is not None and 0 < item.value_net <= PLAUSIBLE_AMOUNT]
    bids = [item.max_bids for item in items if item.max_bids]

    def rounded(numbers: dict[str, float] | None, digits: int) -> dict[str, float] | None:
        return {key: round(value, digits) for key, value in numbers.items()} if numbers else None

    return {
        "tenders": len(items),
        "priced": len(discounts),
        "at_budget": sum(1 for item in items if item.at_budget),
        "discount_pct": rounded(quantiles(discounts), 1) if len(discounts) >= min_sample else None,
        "award_value": rounded(quantiles(values), 0) if len(values) >= min_sample else None,
        "bids_median": statistics.median(bids) if len(bids) >= min_sample else None,
    }


def prices_for(budget: Decimal | float | None, discount_pct: dict[str, float] | None) -> dict[str, float] | None:
    """The winning prices those discounts mean for this budget: `low` at the larger discount."""
    if not budget or not discount_pct:
        return None
    amount = float(budget)
    return {
        "low": round(amount * (1 - discount_pct["p75"] / 100)),
        "median": round(amount * (1 - discount_pct["median"] / 100)),
        "high": round(amount * (1 - discount_pct["p25"] / 100)),
    }


def closest_in_size(items: list[AwardedProcess], budget: Decimal | float | None,
                    budgets: dict[uuid.UUID, Any], count: int) -> list[AwardedProcess]:
    """The `count` tenders nearest this budget in size (by ratio), newest first; the
    newest ones when there is no budget to compare."""
    def distance(item: AwardedProcess) -> float:
        other = budgets.get(item.process_id)
        if not budget or not other or other <= 0:
            return math.inf
        return abs(math.log(float(other) / float(budget)))

    if budget:
        items = sorted(items, key=lambda item: (distance(item), str(item.process_id)))[:count]
    return sorted(items, key=lambda item: (item.awarded_on, str(item.process_id)), reverse=True)[:count]


async def price_check(conn: AsyncConnection, process_id: uuid.UUID, *, examples: int = 10) -> dict[str, Any] | None:
    """None when the tender has no rollup row yet (it is built each night)."""
    signals = await compute_bid_signals(conn, process_id)
    if signals is None:
        return None
    target = (await conn.execute(sa.text("""
        SELECT r.estimated_value_net, r.buyer_entity_id, r.cpv_prefix_4, r.procedure_type,
               p.title, buyer.canonical_name AS buyer_name
        FROM process_rollups r
        JOIN procurement_processes p ON p.id = r.process_id
        LEFT JOIN entities buyer ON buyer.id = r.buyer_entity_id
        WHERE r.process_id = :process_id
    """), {"process_id": process_id})).mappings().one()
    budget = target["estimated_value_net"]
    if budget is not None and not 0 < budget <= PLAUSIBLE_AMOUNT:
        budget = None
    base = {"process_id": process_id, "as_of": signals.as_of, "period_from": signals.period_from}

    group: list[AwardedProcess] = []
    if signals.group_cpv:
        # The bid report's group again (same ladder step, same procedure kind).
        conditions = ["cpv_prefix_4 = :cpv" if len(signals.group_cpv) == 4 else "left(cpv_prefix_4, 2) = :cpv"]
        if signals.group_nuts:
            conditions.append("left(nuts_code, 4) = :nuts")
        group = await _awarded(conn, " AND ".join(conditions),
                               {**base, "cpv": signals.group_cpv, "nuts": signals.group_nuts})
        if signals.group_procedures != MIXED_GROUP:
            group = [item for item in group if procedure_group(item.procedure_type) == signals.group_procedures]

    buyer: list[AwardedProcess] = []
    if target["buyer_entity_id"] and target["cpv_prefix_4"]:
        buyer = await _awarded(conn, "buyer_entity_id = :buyer AND cpv_prefix_4 = :cpv4",
                               {**base, "buyer": target["buyer_entity_id"], "cpv4": target["cpv_prefix_4"]})

    market = summarize(group)
    own = summarize(buyer, min_sample=BUYER_MIN_SAMPLE)
    priced = [item for item in group if item.discount is not None and Decimal("-1") < item.discount < 1]
    details: dict[uuid.UUID, Any] = {}
    if priced:
        rows = (await conn.execute(sa.text("""
            SELECT r.process_id, p.title, buyer.canonical_name AS buyer_name, r.estimated_value_net
            FROM process_rollups r
            JOIN procurement_processes p ON p.id = r.process_id
            LEFT JOIN entities buyer ON buyer.id = r.buyer_entity_id
            WHERE r.process_id = ANY(:ids)
        """), {"ids": [item.process_id for item in priced]})).mappings().all()
        details = {row["process_id"]: row for row in rows}
    priced = closest_in_size(priced, budget, {key: row["estimated_value_net"] for key, row in details.items()},
                             examples)
    return {
        "process_id": str(process_id),
        "title": target["title"],
        "buyer_name": target["buyer_name"],
        "budget": budget,
        "cpv_group": target["cpv_prefix_4"],
        "group": signals.group,
        "group_procedures": GROUP_PROCEDURE_LABELS[signals.group_procedures],
        "period_from": signals.period_from,
        "as_of": signals.as_of,
        "market": market,
        "market_prices": prices_for(budget, market["discount_pct"]),
        "buyer": own,
        "buyer_prices": prices_for(budget, own["discount_pct"]),
        "examples": [
            {"process_id": str(item.process_id), "title": details.get(item.process_id, {}).get("title"),
             "buyer_name": details.get(item.process_id, {}).get("buyer_name"),
             "budget": (budget_of := details.get(item.process_id, {}).get("estimated_value_net")),
             # The price the discount was measured on (the contract's, when the award only
             # repeats the budget).
             "winning_price": round(float(budget_of) * (1 - float(item.discount))) if budget_of else None,
             "discount_pct": round(float(item.discount) * 100, 1), "awarded_on": item.awarded_on}
            for item in priced
        ],
    }
