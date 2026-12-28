"""Conservative unit-price comparisons with inspectable source evidence."""
from __future__ import annotations

import uuid
from datetime import date, timedelta
from statistics import median

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.domain.tables import procurement_acts, procurement_line_items


async def benchmark_line(conn: AsyncConnection, line_id: uuid.UUID, *, lookback_days: int = 730) -> dict | None:
    target = (await conn.execute(sa.select(procurement_line_items, procurement_acts.c.process_id)
                                .join(procurement_acts, procurement_acts.c.id == procurement_line_items.c.act_id)
                                .where(procurement_line_items.c.id == line_id))).mappings().first()
    if target is None:
        return None
    result = {'line_id': str(line_id), 'unit': target['unit'], 'currency': target['currency'],
              'tax_basis': target['tax_basis'], 'sample_size': 0, 'median': None,
              'minimum': None, 'maximum': None, 'difference_percent': None, 'samples': [],
              'methodology': 'Exact normalized description, CPV, unit, currency and tax basis; '
                             'one latest contract observation per other process; nominal prices, no inflation adjustment.'}
    if any(target[key] is None for key in ('unit', 'unit_price', 'currency', 'cpv_code', 'process_id')):
        return {**result, 'status': 'NOT_COMPARABLE'}
    candidates = (await conn.execute(sa.text('''
        SELECT DISTINCT ON (a.process_id) li.id, li.unit_price, li.quantity,
               a.process_id, a.publication_date, li.source_record_id, li.evidence
        FROM procurement_line_items li JOIN procurement_acts a ON a.id = li.act_id
        WHERE li.specification_key = :spec AND li.cpv_code = :cpv AND li.unit = :unit
          AND li.currency = :currency AND li.tax_basis = :tax AND li.unit_price IS NOT NULL
          AND a.act_type = 'CONTRACT' AND a.agreement_type IN ('STANDARD', 'CALL_OFF')
          AND a.process_id IS NOT NULL AND a.process_id <> :process_id
          AND a.publication_date BETWEEN :start AND :end
          AND procintel_act_is_analytics_eligible(a.id)
        ORDER BY a.process_id, a.publication_date DESC, a.updated_at DESC, li.id
    '''), {'spec': target['specification_key'], 'cpv': target['cpv_code'], 'unit': target['unit'],
           'currency': target['currency'], 'tax': target['tax_basis'], 'process_id': target['process_id'],
           'start': date.today() - timedelta(days=lookback_days), 'end': date.today()})).mappings().all()
    values = [float(row['unit_price']) for row in candidates]
    result.update(sample_size=len(values), samples=[dict(row) for row in candidates[:50]])
    if len(values) < 3:
        return {**result, 'status': 'INSUFFICIENT_DATA'}
    middle = median(values)
    return {**result, 'status': 'COMPARABLE', 'median': middle, 'minimum': min(values), 'maximum': max(values),
            'difference_percent': (float(target['unit_price']) / middle - 1) * 100 if middle else None}


# --- a tender's items against signed contracts -------------------------------

# Contract prices this many times above or below the tender's own are more
# likely another pack size behind the same unit label, so they are left out.
PLAUSIBLE_RATIO = (0.1, 10.0)
# Prices of the same item sit close together; a description whose contract
# prices spread wider (upper quartile over three times the lower) names a
# category ("Γραφική ύλη"), not an item.
MAX_SPREAD = 3.0
MIN_CONTRACTS = 3
MAX_ITEMS = 300

_TENDER_ITEMS = sa.text(
    """
    SELECT DISTINCT ON (li.specification_key, li.unit, li.cpv_code)
           li.id, li.description, li.specification_key, li.unit, li.cpv_code, li.currency, li.tax_basis,
           li.unit_price, li.quantity,li.evidence,li.source_record_id
    FROM procurement_line_items li
    JOIN procurement_acts a ON a.id = li.act_id
    WHERE a.process_id = :process_id AND a.act_type IN ('NOTICE','TED_NOTICE','APPROVED_REQUEST', 'REQUEST') AND a.is_current
      AND (:lot='ALL' OR EXISTS(SELECT 1 FROM procurement_lots l WHERE l.id=li.lot_id AND btrim(l.source_lot_id)=:lot))
      AND li.unit_price > 0 AND li.cpv_code IS NOT NULL AND li.unit IS NOT NULL AND li.currency IS NOT NULL
    ORDER BY li.specification_key, li.unit, li.cpv_code, (a.act_type = 'NOTICE') DESC,
             a.publication_date DESC NULLS LAST, li.id
    LIMIT :max_items
    """
)

# The latest contract line per other tender for the same item, signed before the tender.
_CONTRACT_PRICES = sa.text(
    """
    SELECT DISTINCT ON (li.specification_key, li.unit, li.cpv_code, li.currency, li.tax_basis, a.process_id)
           li.specification_key, li.unit, li.cpv_code, li.currency, li.tax_basis, li.unit_price,
           a.publication_date, process.buyer_entity_id,li.evidence,li.quantity,li.source_record_id,a.process_id
    FROM procurement_line_items li
    JOIN procurement_acts a ON a.id = li.act_id
    JOIN procurement_processes process ON process.id = a.process_id
    WHERE li.specification_key = ANY(:keys) AND li.unit_price > 0
      AND a.act_type = 'CONTRACT' AND a.agreement_type IN ('STANDARD', 'CALL_OFF')
      AND a.process_id <> :process_id
      AND a.publication_date >= :start AND a.publication_date < :as_of
      AND procintel_act_is_analytics_eligible(a.id)
    ORDER BY li.specification_key, li.unit, li.cpv_code, li.currency, li.tax_basis, a.process_id,
             a.publication_date DESC, li.id
    """
)


def _spread_ok(prices: list[float]) -> bool:
    if len(prices) < 2:
        return True
    ordered = sorted(prices)
    p25, p75 = ordered[(len(ordered) - 1) // 4], ordered[(3 * (len(ordered) - 1)) // 4]
    return p25 > 0 and p75 / p25 <= MAX_SPREAD


async def tender_unit_prices(
    conn: AsyncConnection, process_id: uuid.UUID, *, as_of: date | None = None, lookback_days: int = 730,lot: str="ALL",
) -> dict | None:
    """How the tender's own unit prices compare with signed contracts for the
    very same item (same description, CPV, unit and currency) before it:
    contracts of other buyers (the market) and the buyer's own last price,
    kept apart because a buyer re-buying at its own price says nothing about
    the market. None when the tender lists no priced items."""
    items = (await conn.execute(_TENDER_ITEMS, {"process_id": str(process_id), "max_items": MAX_ITEMS,"lot":lot})).mappings().all()
    if not items:
        return None
    if as_of is None:  # the day the tender was first published: later contracts do not count
        as_of = (await conn.execute(sa.text(
            "SELECT min(publication_date) FROM procurement_acts WHERE process_id = :id "
            "AND act_type IN ('NOTICE', 'REQUEST') AND is_current"
        ), {"id": str(process_id)})).scalar() or date.today()
    buyer = (await conn.execute(sa.text("SELECT buyer_entity_id FROM procurement_processes WHERE id = :id"),
                                {"id": str(process_id)})).scalar()
    observed = (await conn.execute(_CONTRACT_PRICES, {
        "keys": sorted({item["specification_key"] for item in items}), "process_id": str(process_id),
        "start": as_of - timedelta(days=lookback_days), "as_of": as_of,
    })).mappings().all()
    by_item: dict[tuple, list] = {}
    for row in observed:
        by_item.setdefault(
            (row["specification_key"], row["unit"], row["cpv_code"], row["currency"], row["tax_basis"]), []
        ).append(row)
    low, high = PLAUSIBLE_RATIO
    market, own = [], []
    for item in items:
        rows = by_item.get((item["specification_key"], item["unit"], item["cpv_code"], item["currency"],
                            item["tax_basis"]), [])
        price = float(item["unit_price"])
        line = {"line_id": str(item["id"]), "description": item["description"], "unit": item["unit"],
                "unit_price": price, "quantity": float(item["quantity"]) if item["quantity"] else None}
        others = [row for row in rows if buyer is None or row["buyer_entity_id"] != buyer]
        # Mark controls separately. Never silently mix an adjusted series into nominal history.
        quantity=line["quantity"]
        delivery=(item["evidence"] or {}).get("delivery_terms")
        comparable=[r for r in others if quantity and r["quantity"] and 0.5<=float(r["quantity"])/quantity<=2
                  and delivery and (r["evidence"] or {}).get("delivery_terms")==delivery]
        line.update(controlled_n=len(comparable),delivery_terms=delivery,
            controlled_median=median([float(r["unit_price"]) for r in comparable]) if len(comparable)>=MIN_CONTRACTS and len({r["buyer_entity_id"] for r in comparable})>=2 else None,
            comparisons=[dict(process=str(r["process_id"]),source=str(r["source_record_id"]),quantity=float(r["quantity"]) if r["quantity"] else None,
                day=r["publication_date"].isoformat(),price=float(r["unit_price"])) for r in others[:10]])
        prices = [float(row["unit_price"]) for row in others]
        buyers = {row["buyer_entity_id"] for row in others}
        if len(prices) >= MIN_CONTRACTS and len(buyers) >= 2 and _spread_ok(prices):
            ratio = median(prices) / price
            if low <= ratio <= high:
                market.append({**line, "contract_median": median(prices), "contracts": len(prices),
                               "buyers": len(buyers), "difference_pct": (ratio - 1) * 100})
        mine = sorted((row for row in rows if buyer is not None and row["buyer_entity_id"] == buyer),
                      key=lambda row: row["publication_date"], reverse=True)
        if mine and low <= float(mine[0]["unit_price"]) / price <= high:
            last = float(mine[0]["unit_price"])
            own.append({**line, "last_price": last, "last_on": mine[0]["publication_date"].isoformat(),
                        "difference_pct": (last / price - 1) * 100})
    return {
        "items": len(items),
        "compared": len(market),
        "median_difference_pct": median([line["difference_pct"] for line in market]) if market else None,
        "lines": sorted(market, key=lambda line: line["difference_pct"])[:20],
        "bought_before": len(own),
        "bought_before_difference_pct": median([line["difference_pct"] for line in own]) if own else None,
        "bought_before_lines": own[:20],
        "as_of": as_of.isoformat(),
    }
