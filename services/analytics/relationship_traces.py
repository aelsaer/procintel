"""Relationship traces: how tied a buyer is to the supplier it usually picks.

A company new to a buyer wants to know whether the buyer's usual supplier has a
hold that the newcomer odds do not show. Each trace is read only from records
published before a date, between one buyer and one company, in one field (the
first four CPV digits):

1. dependency   how much of the company's public work comes from this buyer,
                and how much of the buyer's work in the field goes to it;
2. home         how much of the company's work in the field is with this buyer,
                and with how many buyers in the field it has worked at all;
3. single bid   how often the buyer's tenders drew a single offer;
4. direct       how much of the buyer's direct-award work goes to the company,
                and how many of its small direct awards come in runs that add
                up above the lowest procurement threshold;
5. amended up   how often the buyer's contracts, and the company's contracts
                with it, were amended to a higher value;
6. cancelled    how often the buyer's tenders were cancelled, and how many
                cancelled tenders in the field the company then won;
7. shared details between competing bidders (address, phone, e-mail domain):
                not computed. Losing bidders are known for too few tenders.

These describe a pattern between a buyer and a company, never people and never
intent. A trace can have an ordinary explanation (a specialised supplier, a
small market, an urgent need), so it is worded as a business risk for a
newcomer, never as a finding about anyone. services/analytics/backtests/
relationship_traces.py measures which of them tell anything the newcomer odds
do not already say; none enters the verdict before it is measured.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from .bid_signals import COMPETITIVE_GROUP, DIRECT_GROUP, percent, procedure_group
from .risk_indicators import procurement_thresholds

# A contract is "amended up" when an amendment states a total this much higher.
AMENDED_UP_RATIO = Decimal("1.05")
# Amounts ten times the contract are more likely a typing slip than an amendment.
AMENDED_UP_LIMIT = Decimal("10")
# Small direct awards to one company this close together count as one run.
SPLIT_RUN_DAYS = 90
# A cancellation is often recorded weeks after the notice; younger notices
# would be counted as not cancelled only because nobody has looked yet.
CANCEL_SETTLE_DAYS = 60
# Fewer records than this and a share says nothing.
MIN_RECORDS = 3
MIN_BUYER_RECORDS = 5
DEFAULT_THRESHOLD = Decimal("30000")


@dataclass(frozen=True)
class BuyerProcess:
    """One of the buyer's processes, as far as it was known before the date."""

    process_id: uuid.UUID
    cpv4: str | None
    procedure_type: str | None
    supplier_ids: tuple[uuid.UUID, ...]
    awarded_on: date | None
    notice_on: date | None
    max_bids: int | None = None
    cancellation_known: bool = False
    cancelled: bool = False
    value_net: Decimal | None = None
    has_contract: bool = False


@dataclass(frozen=True)
class SupplierTotals:
    """The company's awarded processes before the date, from every buyer."""

    awards: int = 0
    awards_here: int = 0          # from this buyer
    class_awards: int = 0         # in the field
    class_awards_here: int = 0    # in the field, from this buyer
    class_buyers: int = 0         # distinct buyers in the field
    buyers: int = 0               # distinct buyers


@dataclass(frozen=True)
class RelationshipTraces:
    since: date
    as_of: date
    supplier_id: uuid.UUID | None
    cpv4: str | None
    # The buyer.
    buyer_awards: int = 0
    buyer_class_awards: int = 0
    competitive_with_bids: int = 0
    single_bid: int = 0
    direct_awards: int = 0
    contracts: int = 0
    amended_up: int = 0
    tenders_cancel_known: int = 0
    cancelled: int = 0
    # The buyer and the company.
    supplier: SupplierTotals | None = None
    buyer_class_to_supplier: int = 0
    direct_to_supplier: int = 0
    supplier_contracts_here: int = 0
    supplier_amended_up_here: int = 0
    split_awards: int = 0
    cancelled_before_supplier_win: int = 0

    def features(self) -> dict[str, float | None]:
        """Each trace as a number, or None when there is too little to tell."""
        s = self.supplier
        has = self.supplier_id is not None and s is not None

        def share(part: int, whole: int, minimum: int = MIN_RECORDS) -> float | None:
            return percent(part, whole) if whole >= minimum else None

        return {
            "supplier_dependency_pct": share(s.awards_here, s.awards) if has else None,
            "buyer_share_pct": share(self.buyer_class_to_supplier, self.buyer_class_awards) if has else None,
            "home_pct": share(s.class_awards_here, s.class_awards) if has else None,
            "supplier_class_buyers": float(s.class_buyers) if has else None,
            "single_bid_pct": share(self.single_bid, self.competitive_with_bids, MIN_BUYER_RECORDS),
            "direct_to_supplier_pct": share(self.direct_to_supplier, self.direct_awards) if has else None,
            "split_awards": float(self.split_awards) if has else None,
            "amended_up_pct": share(self.amended_up, self.contracts, MIN_BUYER_RECORDS),
            "supplier_amended_up_pct": (
                share(self.supplier_amended_up_here, self.supplier_contracts_here, 2) if has else None
            ),
            "cancelled_pct": share(self.cancelled, self.tenders_cancel_known, MIN_BUYER_RECORDS),
            "cancelled_before_supplier_win": float(self.cancelled_before_supplier_win) if has else None,
        }

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["since"], data["as_of"] = self.since.isoformat(), self.as_of.isoformat()
        data["supplier_id"] = str(self.supplier_id) if self.supplier_id else None
        data["features"] = self.features()
        return data


def split_run_awards(
    awards: Iterable[tuple[date, Decimal]], *, threshold: Decimal, days: int = SPLIT_RUN_DAYS,
) -> int:
    """How many small direct awards belong to runs that add up above the threshold.

    `awards` are one company's direct awards from one buyer in one field, each
    under the threshold. A run is a chain of awards no more than `days` apart."""
    ordered = sorted(awards)
    counted, run, total, last = 0, 0, Decimal(0), None
    for day, value in ordered + [(date.max, Decimal(0))]:
        if last is not None and (day == date.max or (day - last).days > days):
            if run >= 2 and total >= threshold:
                counted += run
            run, total = 0, Decimal(0)
        run, total, last = run + 1, total + value, day
    return counted


def build_traces(
    rows: Iterable[BuyerProcess],
    *,
    supplier_id: uuid.UUID | None,
    cpv4: str | None,
    since: date,
    as_of: date,
    supplier: SupplierTotals | None = None,
    amended_up: frozenset[uuid.UUID] = frozenset(),
    threshold: Decimal = DEFAULT_THRESHOLD,
) -> RelationshipTraces:
    """The traces from the buyer's processes; only what was known before `as_of` counts."""
    rows = list(rows)
    awarded = [r for r in rows if r.awarded_on and since <= r.awarded_on < as_of and r.supplier_ids]
    in_class = [r for r in awarded if cpv4 and r.cpv4 == cpv4]
    competitive = [
        r for r in awarded if procedure_group(r.procedure_type) == COMPETITIVE_GROUP and (r.max_bids or 0) >= 1
    ]
    direct = [r for r in awarded if procedure_group(r.procedure_type) == DIRECT_GROUP]
    direct_ids = {r.process_id for r in direct}
    contracts = [r for r in awarded if r.has_contract]
    settled = as_of - timedelta(days=CANCEL_SETTLE_DAYS)
    tenders = [
        r for r in rows
        if r.notice_on and since <= r.notice_on < settled and r.cancellation_known
        and procedure_group(r.procedure_type) == COMPETITIVE_GROUP
    ]
    found = {
        "buyer_awards": len(awarded),
        "buyer_class_awards": len(in_class),
        "competitive_with_bids": len(competitive),
        "single_bid": sum(1 for r in competitive if r.max_bids == 1),
        "direct_awards": len(direct),
        "contracts": len(contracts),
        "amended_up": sum(1 for r in contracts if r.process_id in amended_up),
        "tenders_cancel_known": len(tenders),
        "cancelled": sum(1 for r in tenders if r.cancelled),
    }
    if supplier_id is not None:
        mine = [r for r in awarded if supplier_id in r.supplier_ids]
        wins_in_class = sorted(r.awarded_on for r in mine if cpv4 and r.cpv4 == cpv4)
        small_direct = [
            (r.awarded_on, r.value_net) for r in mine
            if r.process_id in direct_ids and cpv4 and r.cpv4 == cpv4 and r.value_net is not None and 0 < r.value_net < threshold
        ]
        found.update(
            supplier=supplier,
            buyer_class_to_supplier=sum(1 for r in in_class if supplier_id in r.supplier_ids),
            direct_to_supplier=sum(1 for r in direct if supplier_id in r.supplier_ids),
            supplier_contracts_here=sum(1 for r in mine if r.has_contract),
            supplier_amended_up_here=sum(1 for r in mine if r.has_contract and r.process_id in amended_up),
            split_awards=split_run_awards(small_direct, threshold=threshold),
            cancelled_before_supplier_win=sum(
                1 for r in tenders
                if r.cancelled and cpv4 and r.cpv4 == cpv4 and any(day > r.notice_on for day in wins_in_class)
            ),
        )
    return RelationshipTraces(since=since, as_of=as_of, supplier_id=supplier_id, cpv4=cpv4, **found)


# --- loading -------------------------------------------------------------------

_BUYER_PROCESSES_SQL = sa.text(
    """
    SELECT process_id, cpv_prefix_4, procedure_type, supplier_entity_ids, max_bids_submitted,
           cancellation_known, cancelled, notice_published_on, contract_count,
           COALESCE(first_award_on, first_contract_on) AS awarded_on,
           COALESCE(awarded_value_net, first_contract_value_net) AS value_net
    FROM process_rollups
    WHERE buyer_entity_id = :buyer AND process_id <> :exclude
      AND ((COALESCE(first_award_on, first_contract_on) >= :since
            AND COALESCE(first_award_on, first_contract_on) < :as_of)
           OR (notice_published_on >= :since AND notice_published_on < :as_of))
    """
)
# The amendment states the contract's new total (not the increase), and only
# amendments published before the date count.
_AMENDED_UP_SQL = sa.text(
    """
    SELECT DISTINCT c.process_id
    FROM procurement_acts c
    JOIN act_links l ON l.to_act_id = c.id AND l.link_type = 'AMENDS'
    JOIN procurement_acts m ON m.id = l.from_act_id
    WHERE c.process_id = ANY(:ids) AND c.act_type = 'CONTRACT' AND c.is_current AND c.amount_net > 0
      AND m.amount_net > c.amount_net * :up AND m.amount_net < c.amount_net * :limit
      AND COALESCE(m.submission_date, m.decision_date, m.publication_date) < :as_of
    """
)
_SUPPLIER_TOTALS_SQL = sa.text(
    """
    SELECT count(*) AS awards,
           count(*) FILTER (WHERE r.buyer_entity_id = :buyer) AS awards_here,
           count(*) FILTER (WHERE r.cpv_prefix_4 = :cpv4) AS class_awards,
           count(*) FILTER (WHERE r.cpv_prefix_4 = :cpv4 AND r.buyer_entity_id = :buyer) AS class_awards_here,
           count(DISTINCT r.buyer_entity_id) FILTER (WHERE r.cpv_prefix_4 = :cpv4) AS class_buyers,
           count(DISTINCT r.buyer_entity_id) AS buyers
    FROM process_rollups r
    WHERE r.process_id IN (
            SELECT a.process_id FROM act_parties p JOIN procurement_acts a ON a.id = p.act_id
            WHERE p.entity_id = :supplier AND p.party_role = 'SUPPLIER' AND a.process_id IS NOT NULL)
      AND :supplier = ANY(r.supplier_entity_ids) AND r.process_id <> :exclude
      AND r.buyer_entity_id IS DISTINCT FROM :supplier
      AND COALESCE(r.first_award_on, r.first_contract_on) >= :since
      AND COALESCE(r.first_award_on, r.first_contract_on) < :as_of
    """
)


async def load_traces(
    conn: AsyncConnection,
    *,
    buyer_id: uuid.UUID,
    supplier_id: uuid.UUID | None,
    cpv4: str | None,
    since: date,
    as_of: date,
    exclude_process: uuid.UUID | None = None,
) -> RelationshipTraces:
    """The traces between a buyer and a company in a field, as known before `as_of`."""
    params = {"buyer": buyer_id, "since": since, "as_of": as_of, "exclude": exclude_process or uuid.UUID(int=0)}
    rows = [
        BuyerProcess(
            process_id=row.process_id, cpv4=row.cpv_prefix_4, procedure_type=row.procedure_type,
            # Some buyers enter themselves as the supplier; that is not a winner.
            supplier_ids=tuple(s for s in row.supplier_entity_ids or () if s != buyer_id),
            awarded_on=row.awarded_on, notice_on=row.notice_published_on, max_bids=row.max_bids_submitted,
            cancellation_known=bool(row.cancellation_known), cancelled=bool(row.cancelled),
            value_net=row.value_net, has_contract=bool(row.contract_count),
        )
        for row in (await conn.execute(_BUYER_PROCESSES_SQL, params)).all()
    ]
    with_contract = [
        r.process_id for r in rows if r.has_contract and r.awarded_on and since <= r.awarded_on < as_of
    ]
    amended: frozenset[uuid.UUID] = frozenset()
    if with_contract:
        amended = frozenset(
            row.process_id for row in (await conn.execute(_AMENDED_UP_SQL, {
                "ids": with_contract, "up": AMENDED_UP_RATIO, "limit": AMENDED_UP_LIMIT, "as_of": as_of,
            })).all()
        )
    totals = None
    if supplier_id is not None:
        row = (await conn.execute(_SUPPLIER_TOTALS_SQL, {
            **params, "supplier": supplier_id, "cpv4": cpv4,
        })).mappings().one()
        totals = SupplierTotals(**{key: int(value or 0) for key, value in row.items()})
    thresholds = procurement_thresholds()
    return build_traces(
        rows, supplier_id=supplier_id, cpv4=cpv4, since=since, as_of=as_of, supplier=totals,
        amended_up=amended, threshold=thresholds[0] if thresholds else DEFAULT_THRESHOLD,
    )
