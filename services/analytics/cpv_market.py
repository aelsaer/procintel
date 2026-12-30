"""Per-CPV market view: who wins, who takes buyers from whom (backlog W-05).

Built on `process_rollups` with the same rules as the bid signals, so a market
page and a bid brief never disagree:

* money is credited per award to a single named winner; consortium and
  multi-member value is reported as unallocated;
* only awards before `as_of` count;
* rates that depend on history (newcomer wins) need 12 covered months.

"Who beats whom" without published losing bids is measured by succession: at
the same buyer, for the same 8-digit CPV (the same thing bought again), does
the next award go to the same company or to another one? The repeat rate is how
often the same supplier won again. These are observed sequences, not claims
about who bid; a buyer that spreads small purchases shows a low repeat rate.
"""

from __future__ import annotations

import re
import statistics
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from services.analytics.bid_signals import (
    DEFAULT_MIN_SAMPLE,
    NON_COMPETITIVE,
    AwardedProcess,
    _competitor_regions,
    covered_months_before,
    display_name,
    euros,
    monthly_awards,
    newcomer_wins,
    percent,
    price_discount,
    procedure_category,
    quantiles,
    value_shares,
    winner_shares,
)
from services.analytics.odds import FULL_HISTORY_MONTHS

_CPV_PREFIX = re.compile(r"^[0-9]{2,8}$")
_NUTS_PREFIX = re.compile(r"^EL[0-9A-Z]{0,3}$")


@dataclass(frozen=True)
class MarketAward:
    award: AwardedProcess
    nuts_code: str | None
    cpv_code: str | None = None  # primary 8-digit CPV of the process


def credited(award: AwardedProcess) -> tuple[tuple[uuid.UUID, Decimal], ...]:
    """Money credited per winner for one process (see value_shares)."""
    if award.value_net is None or award.value_net <= 0:
        return ()
    if award.allocations:
        return award.allocations
    return ((award.supplier_ids[0], award.value_net),) if len(award.supplier_ids) == 1 else ()


def leaderboard(rows: list[MarketAward], *, limit: int = 15) -> list[dict[str, Any]]:
    wins: Counter[uuid.UUID] = Counter()
    value: dict[uuid.UUID, Decimal] = defaultdict(Decimal)
    buyers: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    regions: dict[uuid.UUID, set[str]] = defaultdict(set)
    last: dict[uuid.UUID, date] = {}
    for row in rows:
        for supplier in row.award.supplier_ids:
            wins[supplier] += 1
            if row.award.buyer_entity_id:
                buyers[supplier].add(row.award.buyer_entity_id)
            if row.nuts_code:
                regions[supplier].add(row.nuts_code[:4])
            last[supplier] = max(last.get(supplier, row.award.awarded_on), row.award.awarded_on)
        for supplier, amount in credited(row.award):
            value[supplier] += amount
    total_value = sum(value.values(), Decimal(0))
    total_wins = sum(wins.values())
    ranked = sorted(wins, key=lambda s: (-value.get(s, Decimal(0)), -wins[s], -last[s].toordinal()))[:limit]
    return [
        {
            "supplier_id": supplier,
            "wins": wins[supplier],
            "wins_share_pct": percent(wins[supplier], total_wins),
            "value": value.get(supplier, Decimal(0)),
            "value_share_pct": percent(float(value.get(supplier, 0)), float(total_value)),
            "buyers": len(buyers[supplier]),
            "regions": sorted(regions[supplier]),
            "last_win": last[supplier],
        }
        for supplier in ranked
    ]


def value_hhi(rows: list[MarketAward]) -> float | None:
    value: dict[uuid.UUID, Decimal] = defaultdict(Decimal)
    for row in rows:
        for supplier, amount in credited(row.award):
            value[supplier] += amount
    total = sum(value.values(), Decimal(0))
    if not total:
        return None
    return round(sum((100.0 * float(v) / float(total)) ** 2 for v in value.values()), 0)


def successions(rows: list[MarketAward]) -> dict[str, Any]:
    """Consecutive single-winner awards at the same buyer for the same CPV:
    did the same supplier win again, or did another one follow?"""
    sequences: dict[tuple[uuid.UUID, str | None], list[AwardedProcess]] = defaultdict(list)
    for row in rows:
        if row.award.buyer_entity_id and len(row.award.supplier_ids) == 1:
            sequences[(row.award.buyer_entity_id, row.cpv_code)].append(row.award)
    kept = 0
    takeovers: Counter[tuple[uuid.UUID, uuid.UUID]] = Counter()
    counts: dict[uuid.UUID, list[int]] = defaultdict(lambda: [0, 0])
    for (buyer, _), awards in sequences.items():
        awards.sort(key=lambda a: (a.awarded_on, str(a.process_id)))
        for previous, current in zip(awards, awards[1:]):
            if previous.supplier_ids[0] == current.supplier_ids[0]:
                kept += 1
                counts[buyer][0] += 1
            else:
                takeovers[(previous.supplier_ids[0], current.supplier_ids[0])] += 1
                counts[buyer][1] += 1
    per_buyer = {buyer: (value[0], value[1]) for buyer, value in counts.items()}
    transitions = kept + sum(takeovers.values())
    return {
        "transitions": transitions,
        "kept": kept,
        "retention_pct": percent(kept, transitions) if transitions else None,
        "takeovers": takeovers,
        "per_buyer": per_buyer,
    }


def buyer_table(rows: list[MarketAward], per_buyer: dict[uuid.UUID, tuple[int, int]], *, limit: int = 15) -> list[dict]:
    grouped: dict[uuid.UUID, list[AwardedProcess]] = defaultdict(list)
    for row in rows:
        if row.award.buyer_entity_id:
            grouped[row.award.buyer_entity_id].append(row.award)
    table = []
    for buyer, awards in grouped.items():
        money = value_shares(awards)
        distinct, top_by_count, top_count_share, _ = winner_shares(awards)
        kept, changed = per_buyer.get(buyer, (0, 0))
        table.append({
            "buyer_id": buyer,
            "awards": len(awards),
            "value": money.total,
            "distinct_winners": distinct,
            "top_supplier_id": money.top_supplier or top_by_count,
            "top_supplier_value_share_pct": money.top_share_pct if money.top_supplier else None,
            "top_supplier_wins_share_pct": top_count_share,
            "retention_pct": percent(kept, kept + changed) if kept + changed else None,
            "transitions": kept + changed,
        })
    table.sort(key=lambda item: (-item["value"], -item["awards"]))
    return table[:limit]


def region_table(rows: list[MarketAward]) -> list[dict[str, Any]]:
    grouped: dict[str, list[AwardedProcess]] = defaultdict(list)
    for row in rows:
        grouped[(row.nuts_code or "")[:4] or "—"].append(row.award)
    table = []
    for region, awards in grouped.items():
        money = value_shares(awards)
        distinct, top_by_count, _, _ = winner_shares(awards)
        table.append({
            "nuts2": region, "awards": len(awards), "value": money.total, "distinct_winners": distinct,
            "top_supplier_id": money.top_supplier or top_by_count,
            "top_supplier_value_share_pct": money.top_share_pct if money.top_supplier else None,
        })
    table.sort(key=lambda item: (-item["value"], -item["awards"]))
    return table


def market_insights(summary: dict[str, Any], succession: dict[str, Any], leaders: list[dict]) -> list[str]:
    """A few plain-language headlines, each stating its numbers."""
    lines: list[str] = []
    if succession["transitions"] >= DEFAULT_MIN_SAMPLE:
        lines.append(
            f"Όταν ο ίδιος φορέας ξαναγόρασε τον ίδιο κωδικό CPV, ο ίδιος ανάδοχος κέρδισε ξανά σε "
            f"{succession['kept']} από {succession['transitions']} περιπτώσεις ({succession['retention_pct']:.0f}%)."
        )
    if leaders and summary["allocated_value"] > 0:
        top3 = sum(float(item["value"]) for item in leaders[:3])
        lines.append(
            f"Οι 3 μεγαλύτεροι ανάδοχοι πήραν το {percent(top3, float(summary['allocated_value'])):.0f}% "
            f"της κατανεμημένης αξίας ({euros(summary['allocated_value'])})."
        )
    if summary.get("newcomer_rate_pct") is not None:
        lines.append(f"Νέοι προμηθευτές κέρδισαν το {summary['newcomer_rate_pct']:.0f}% των αναθέσεων.")
    if summary.get("non_competitive_share_pct") is not None:
        lines.append(f"Το {summary['non_competitive_share_pct']:.0f}% των αναθέσεων έγινε χωρίς διαγωνισμό "
                     "(απευθείας ανάθεση ή διαπραγμάτευση χωρίς δημοσίευση).")
    return lines


# --- database access ---------------------------------------------------------

_MARKET_SQL = sa.text(
    """
    SELECT process_id, buyer_entity_id, supplier_entity_ids, nuts_code, primary_cpv_code,
           COALESCE(first_award_on, first_contract_on) AS awarded_on,
           max_bids_submitted, estimated_value_net, awarded_value_net, first_contract_value_net,
           submission_window_days, days_contract_to_first_payment, procedure_type,
           COALESCE(valued_total_net, awarded_value_net, first_contract_value_net) AS value_net,
           allocated_supplier_ids, allocated_values_net
    FROM process_rollups
    WHERE supplier_count > 0
      AND COALESCE(first_award_on, first_contract_on) >= :period_from
      AND COALESCE(first_award_on, first_contract_on) < :as_of
      AND primary_cpv_code LIKE :cpv_like
      AND (CAST(:nuts AS text) IS NULL OR nuts_code LIKE :nuts || '%')
    """
)


def validate_market_filters(cpv_prefix: str, nuts: str | None) -> tuple[str, str | None]:
    cpv = cpv_prefix.strip()
    if not _CPV_PREFIX.match(cpv):
        raise ValueError("CPV prefix must be 2 to 8 digits")
    region = nuts.strip().upper() if nuts and nuts.strip() else None
    if region is not None and not _NUTS_PREFIX.match(region):
        raise ValueError("NUTS prefix must look like EL, EL4, EL43 or EL431")
    return cpv, region


async def compute_cpv_market(
    conn: AsyncConnection,
    cpv_prefix: str,
    *,
    nuts: str | None = None,
    years: int = 3,
    as_of: date | None = None,
    min_sample: int = DEFAULT_MIN_SAMPLE,
    min_history_months: int = FULL_HISTORY_MONTHS,
) -> dict[str, Any]:
    cpv, region = validate_market_filters(cpv_prefix, nuts)
    as_of = as_of or date.today()
    period_from = as_of - timedelta(days=365 * years)
    raw_rows = (await conn.execute(_MARKET_SQL, {
        "period_from": period_from, "as_of": as_of, "cpv_like": f"{cpv}%", "nuts": region,
    })).all()
    priced = {
        row.process_id: price_discount(row.estimated_value_net, row.awarded_value_net, row.first_contract_value_net)
        for row in raw_rows
    }
    rows = [
        MarketAward(
            award=AwardedProcess(
                process_id=row.process_id, buyer_entity_id=row.buyer_entity_id, awarded_on=row.awarded_on,
                supplier_ids=tuple(row.supplier_entity_ids or ()), max_bids=row.max_bids_submitted,
                discount=priced[row.process_id][0], at_budget=priced[row.process_id][1],
                window_days=row.submission_window_days,
                payment_delay_days=row.days_contract_to_first_payment, procedure_type=row.procedure_type,
                value_net=row.value_net,
                allocations=tuple(zip(row.allocated_supplier_ids or (), row.allocated_values_net or ())),
            ),
            nuts_code=row.nuts_code,
            cpv_code=row.primary_cpv_code,
        )
        for row in raw_rows
    ]
    awards = [row.award for row in rows]
    money = value_shares(awards)
    distinct, _, _, count_hhi = winner_shares(awards)
    leaders = leaderboard(rows)
    succession = successions(rows)

    history_months = covered_months_before(as_of, await monthly_awards(conn))
    newcomer_rate = None
    buyers = sorted({a.buyer_entity_id for a in awards if a.buyer_entity_id}, key=str)
    winners = sorted({s for a in awards for s in a.supplier_ids}, key=str)
    if history_months >= min_history_months and len(awards) >= min_sample and buyers and winners:
        pairs = (await conn.execute(sa.text(
            """
            SELECT buyer_entity_id, supplier_id, min(COALESCE(first_award_on, first_contract_on)) AS first_on
            FROM process_rollups, unnest(supplier_entity_ids) AS supplier_id
            WHERE buyer_entity_id = ANY(:buyers)
              AND supplier_entity_ids && CAST(:winners AS uuid[])
              AND supplier_id = ANY(:winners)
              AND COALESCE(first_award_on, first_contract_on) < :as_of
            GROUP BY 1, 2
            """
        ), {"buyers": buyers, "winners": winners, "as_of": as_of})).all()
        first = {(p.buyer_entity_id, p.supplier_id): p.first_on for p in pairs}
        newcomer_rate = percent(newcomer_wins(awards, first), len(awards))

    categories = Counter(c for a in awards if (c := procedure_category(a.procedure_type)))
    known_procedures = sum(categories.values())
    discounts = [float(a.discount) * 100 for a in awards
                 if a.discount is not None and Decimal("-1") < a.discount < Decimal("1")]
    bids = [float(a.max_bids) for a in awards if a.max_bids is not None]
    windows = [float(a.window_days) for a in awards if a.window_days is not None and a.window_days >= 0]

    leader_ids = [item["supplier_id"] for item in leaders]
    regions = await _competitor_regions(conn, leader_ids, nuts2=(region or "")[:4] or None,
                                        as_of=as_of, period_from=period_from) if leader_ids else {}
    buyer_rows = buyer_table(rows, succession["per_buyer"])
    region_rows = region_table(rows)
    top_takeovers = succession["takeovers"].most_common(10)
    entity_ids = set(leader_ids) | {b["buyer_id"] for b in buyer_rows} | {
        b["top_supplier_id"] for b in buyer_rows + region_rows if b["top_supplier_id"]
    } | {s for pair, _ in top_takeovers for s in pair}
    names = {}
    if entity_ids:
        names = {r.id: r.canonical_name for r in (await conn.execute(
            sa.text("SELECT id, canonical_name FROM entities WHERE id = ANY(:ids)"),
            {"ids": sorted(entity_ids, key=str)},
        )).all()}
    label_row = (await conn.execute(
        sa.text("SELECT description_el FROM cpv_codes WHERE code = :code"), {"code": cpv.ljust(8, "0")},
    )).first()

    def name(entity_id: uuid.UUID | None) -> str | None:
        return display_name(names.get(entity_id)) if entity_id else None

    summary = {
        "awards": len(awards),
        "value": money.total,
        "allocated_value": money.allocated,
        "unallocated_value": money.unallocated,
        "unallocated_pct": money.unallocated_pct,
        "buyers": len(buyers),
        "winners": distinct,
        "hhi_value": value_hhi(rows),
        "hhi_count": count_hhi,
        "median_award_value": statistics.median([float(a.value_net) for a in awards if a.value_net])
        if any(a.value_net for a in awards) else None,
        "newcomer_rate_pct": newcomer_rate,
        "non_competitive_share_pct": percent(sum(categories[c] for c in NON_COMPETITIVE), known_procedures)
        if known_procedures >= min_sample else None,
        "procedure_mix": dict(categories),
        "discount": quantiles(discounts) if len(discounts) >= min_sample else None,
        "discount_sample": len(discounts),
        # Awards that state exactly the budget, often copied, left out of the discount.
        "discount_at_budget": sum(1 for a in awards if a.at_budget),
        "bids": quantiles(bids) if len(bids) >= min_sample else None,
        "bids_sample": len(bids),
        "median_window_days": statistics.median(windows) if len(windows) >= min_sample else None,
        "window_sample": len(windows),
    }
    return {
        "cpv_prefix": cpv,
        "cpv_label": label_row.description_el if label_row else None,
        "nuts": region,
        "as_of": as_of.isoformat(),
        "period_from": period_from.isoformat(),
        "history_months": history_months,
        "min_history_months": min_history_months,
        "summary": summary,
        "insights": market_insights(summary, succession, leaders),
        "leaders": [
            {**item, "supplier_id": str(item["supplier_id"]), "supplier_name": name(item["supplier_id"]),
             "last_win": item["last_win"].isoformat(),
             "base_nuts": (regions.get(item["supplier_id"]).declared_nuts or regions.get(item["supplier_id"]).registered_nuts)
             if regions.get(item["supplier_id"]) else None,
             "website": regions.get(item["supplier_id"]).website if regions.get(item["supplier_id"]) else None}
            for item in leaders
        ],
        "succession": {
            "transitions": succession["transitions"],
            "kept": succession["kept"],
            "retention_pct": succession["retention_pct"],
            "takeovers": [
                {"from_id": str(a), "from_name": name(a), "to_id": str(b), "to_name": name(b), "count": count}
                for (a, b), count in top_takeovers
            ],
        },
        "buyers": [
            {**item, "buyer_id": str(item["buyer_id"]), "buyer_name": name(item["buyer_id"]),
             "top_supplier_id": str(item["top_supplier_id"]) if item["top_supplier_id"] else None,
             "top_supplier_name": name(item["top_supplier_id"])}
            for item in buyer_rows
        ],
        "regions": [
            {**item, "top_supplier_id": str(item["top_supplier_id"]) if item["top_supplier_id"] else None,
             "top_supplier_name": name(item["top_supplier_id"])}
            for item in region_rows
        ],
    }
