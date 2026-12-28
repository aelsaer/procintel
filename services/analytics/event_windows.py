"""Descriptive event windows. This module is deliberately outside prediction."""

from datetime import date, timedelta
from typing import Literal
from uuid import UUID

from pydantic import Field
import sqlalchemy as sa

from services.product.bid_journal import Entry, Text


class Event(Entry):
    kind: Literal["EVENT"]
    category: Literal[
        "ELECTION",
        "ADMINISTRATION",
        "APPOINTMENT",
        "TRANSFER",
        "FORMATION",
        "REGULATION",
        "FUNDING",
        "EMERGENCY",
    ]
    title: Text
    occurred: date
    days: int = Field(default=365, ge=30, le=730)
    company: UUID
    context: Text | None = None


async def timeline(conn, key, event):
    """Fixed CPV4 and work region. The peer group excludes the selected buyer.
    Supplier dependence uses all observed regions and buyers for the same CPV.
    """
    scope = (
        (
            await conn.execute(
                sa.text("""
        SELECT buyer_entity_id buyer,cpv_prefix_4 cpv,nuts_code nuts,refreshed_at,procedure_type AS route,valued_total_net AS reference_value
        FROM process_rollups WHERE process_id=:process
    """),
                key,
            )
        )
        .mappings()
        .first()
    )
    if not scope or not all(scope[k] for k in ("buyer", "cpv", "nuts")):
        return {"available": False}
    start = event.occurred - timedelta(days=event.days)
    end = event.occurred + timedelta(days=event.days)
    params = dict(
        scope, start=start, end=end, pivot=event.occurred, company=event.company
    )
    rows = (
        (
            await conn.execute(
                sa.text("""
        WITH sample AS MATERIALIZED (
            SELECT r.*, r.first_award_on >= :pivot AS after_event,
                   r.buyer_entity_id=:buyer AS own,
                   (SELECT SUM(v) FROM unnest(r.allocated_supplier_ids,r.allocated_values_net) a(id,v)
                       WHERE a.id=:company) AS supplier_value
            FROM process_rollups r WHERE cpv_prefix_4=:cpv AND first_award_on>=:start
                AND first_award_on<:end AND first_award_on<=CURRENT_DATE AND NOT cancelled
        ), measured AS (
            SELECT *,sum(supplier_value) OVER(PARTITION BY after_event) AS observed
            FROM sample
        )
        , strata AS (
            SELECT extract(quarter FROM first_award_on) season FROM measured
            WHERE nuts_code=:nuts AND own IS NOT NULL AND procedure_type=:route
              AND valued_total_net BETWEEN CAST(:reference_value AS numeric)*0.5 AND CAST(:reference_value AS numeric)*2
            GROUP BY 1 HAVING count(DISTINCT (after_event,own))=4
        ), aligned AS (
            SELECT *,extract(quarter FROM first_award_on) IN (SELECT season FROM strata)
              AND procedure_type=:route AND valued_total_net BETWEEN CAST(:reference_value AS numeric)*0.5
              AND CAST(:reference_value AS numeric)*2 AS matches FROM measured
        )
        SELECT after_event,own,count(*) AS processes,
               count(*) FILTER(WHERE matches) AS matched,
               count(*) FILTER(WHERE matches AND supplier_count>0) AS matched_identified,
               100*sum(supplier_value) FILTER(WHERE matches)/nullif(sum(valued_total_net) FILTER(WHERE matches),0) AS matched_pct,count(DISTINCT buyer_entity_id) AS buyers,
               count(*) FILTER(WHERE :company=ANY(supplier_entity_ids)) AS wins,
               count(*) FILTER(WHERE supplier_count>0) AS identified, count(valued_total_net) AS valued,
               count(max_bids_submitted) AS with_bids, avg(max_bids_submitted) AS mean_bids,
               avg(submission_window_days) AS mean_days,
               avg(award_discount_ratio*100) FILTER(WHERE award_discount_ratio BETWEEN 0 AND 1) AS discount_pct,
               count(procedure_type) AS procedures,
               avg(CASE WHEN nullif(procedure_type,'') IS NOT NULL THEN
                    (procedure_type ILIKE '%απευθείας%' OR procedure_type ILIKE '%direct%')::int END)*100 AS direct_pct,
               sum(valued_total_net) AS total_net,sum(supplier_value) AS supplier_net,
               100*sum(supplier_value)/nullif(sum(valued_total_net),0) AS spend_pct,
               100*sum(supplier_value)/nullif(max(observed),0) AS dependence_pct,
               min(first_award_on) first_day,max(first_award_on) last_day
        FROM aligned WHERE nuts_code=:nuts AND own IS NOT NULL GROUP BY after_event,own
        ORDER BY own DESC,after_event
    """),
                params,
            )
        )
        .mappings()
        .all()
    )
    complete = (
        end <= date.today()
        and len(rows) == 4
        and all(
            r["processes"] >= 10
            and r["identified"] >= 0.8 * r["processes"]
            and r["valued"] >= 0.8 * r["processes"]
            and r["spend_pct"] is not None
            for r in rows
        )
    )
    delta = None
    if complete:
        before, after, peers_before, peers_after = [r["spend_pct"] for r in rows]
        delta = round((after - before) - (peers_after - peers_before), 2)
    matched = None
    if (
        complete
        and scope["reference_value"]
        and all(
            r["matched"] >= 10
            and r["matched_identified"] >= 0.8 * r["matched"]
            and r["matched_pct"] is not None
            for r in rows
        )
    ):
        b, a, pb, pa = [r["matched_pct"] for r in rows]
        matched = round((a - b) - (pa - pb), 2)
    return dict(
        matched_change_pp=matched,
        context=event.context,
        available=True,
        scope=scope,
        windows=rows,
        start=start,
        pivot=event.occurred,
        until_exclusive=end,
        partial=end > date.today(),
        relative_change_pp=delta,
    )
