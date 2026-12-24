"""What a buyer bought and what a company won, counted once per tender.

Shared by the pages (buyer, company, competitor profile) and the chat, so the
same question gets the same number wherever it is asked. The counting is
`market_scope.award_ctes`: contracts and awards, one per tender, the latest
version of an amended contract, amounts over 2 bn € left out as typing slips,
payment orders never.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from services.analytics.market_scope import Scope, award_ctes, own_amount_sql


async def market_summary(conn: AsyncConnection, scope: Scope) -> dict[str, Any]:
    """Per year and overall: tenders, recorded value, buyers, winners, typical tender values,
    and how much the largest winners hold."""
    ctes, params = award_ctes(scope)
    rows = (await conn.execute(sa.text(f"""
        {ctes}, tenders AS (
            SELECT w.award_key, MIN(w.event_date) AS event_date,
                   SUM(COALESCE(w.amount_net, w.amount_gross)) AS amount,
                   MAX(process.buyer_entity_id::TEXT) AS buyer_id
            FROM awards w LEFT JOIN procurement_processes process ON process.id = w.process_id
            GROUP BY w.award_key
        ), winners AS (
            SELECT DISTINCT w.award_key, party.entity_id
            FROM awards w JOIN act_parties party ON party.act_id = w.id
            WHERE party.party_role IN ('SUPPLIER', 'CONTRACTOR') AND party.entity_id IS NOT NULL
        ), named AS (
            SELECT DISTINCT award_key FROM winners
        ), stats AS (
            -- One row per tender: joined to its winners, a tender with 187 winners (school
            -- transport routes) counted its value 187 times.
            SELECT EXTRACT(YEAR FROM t.event_date)::INT AS year,
                   GROUPING(EXTRACT(YEAR FROM t.event_date)::INT) = 1 AS is_total,
                   COUNT(*) AS tenders,
                   SUM(t.amount) AS recorded_value,
                   COUNT(DISTINCT t.buyer_id) AS buyers,
                   COUNT(n.award_key) AS tenders_with_winner,
                   PERCENTILE_CONT(0.25) WITHIN GROUP (ORDER BY t.amount) AS p25_value,
                   PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY t.amount) AS median_value,
                   PERCENTILE_CONT(0.75) WITHIN GROUP (ORDER BY t.amount) AS p75_value
            FROM tenders t LEFT JOIN named n ON n.award_key = t.award_key
            GROUP BY GROUPING SETS ((EXTRACT(YEAR FROM t.event_date)::INT), ())
        ), winner_years AS (
            SELECT EXTRACT(YEAR FROM t.event_date)::INT AS year,
                   GROUPING(EXTRACT(YEAR FROM t.event_date)::INT) = 1 AS is_total,
                   COUNT(DISTINCT wi.entity_id) AS winners
            FROM tenders t JOIN winners wi ON wi.award_key = t.award_key
            GROUP BY GROUPING SETS ((EXTRACT(YEAR FROM t.event_date)::INT), ())
        ), ranked AS (
            SELECT entity_id, ROW_NUMBER() OVER (ORDER BY COUNT(*) DESC, entity_id) AS place
            FROM winners GROUP BY entity_id
        ), shares AS (
            -- Tenders won by the first winner, and by at least one of the first five: a
            -- tender two of them shared counts once, so neither passes 100%.
            SELECT (SELECT COUNT(*) FROM named) AS with_winner,
                   COUNT(DISTINCT w.award_key) FILTER (WHERE r.place = 1) AS top1,
                   COUNT(DISTINCT w.award_key) AS top5
            FROM winners w JOIN ranked r ON r.entity_id = w.entity_id AND r.place <= 5
        )
        -- One statement, so the scope is read once (a second one doubled the time).
        SELECT s.*, COALESCE(wy.winners, 0) AS winners, sh.with_winner, sh.top1, sh.top5
        FROM stats s
        LEFT JOIN winner_years wy ON wy.is_total = s.is_total AND wy.year IS NOT DISTINCT FROM s.year
        CROSS JOIN shares sh
        ORDER BY s.is_total DESC, s.year
    """), params)).mappings().all()

    def year_row(row: Any) -> dict[str, Any]:
        result = {
            "tenders": int(row["tenders"]), "recorded_value": row["recorded_value"], "buyers": int(row["buyers"]),
            "winners": int(row["winners"]), "tenders_with_winner": int(row["tenders_with_winner"]),
            "p25_value": _round(row["p25_value"]), "median_value": _round(row["median_value"]),
            "p75_value": _round(row["p75_value"]),
        }
        if scope.buyer_id:  # always 1, and read as "a single buyer" by the model
            del result["buyers"]
        return result

    total = next((row for row in rows if row["is_total"]), None)
    overall = year_row(total) if total is not None else None
    with_winner = int(total["with_winner"] or 0) if total is not None else 0
    if overall is not None and with_winner:
        # Of the tenders with a named winner.
        overall["top_winner_share_pct"] = round(100 * int(total["top1"] or 0) / with_winner, 1)
        overall["top5_winners_share_pct"] = round(100 * int(total["top5"] or 0) / with_winner, 1)
    return {
        "overall": overall,
        "by_year": [{"year": int(row["year"]), **year_row(row)} for row in rows
                    if not row["is_total"] and row["year"] is not None],
    }


def _round(value: Any) -> int | None:
    return None if value is None else int(round(float(value)))


async def cpv_mix(conn: AsyncConnection, scope: Scope, *, limit: int = 10) -> list[dict[str, Any]]:
    """Tenders and value per 4-digit CPV group of the tenders' main codes. A tender
    with main codes in two groups counts in both."""
    ctes, params = award_ctes(scope)
    rows = (await conn.execute(sa.text(f"""
        {ctes}, tenders AS (
            SELECT w.award_key, SUM(COALESCE(w.amount_net, w.amount_gross)) AS amount
            FROM awards w GROUP BY w.award_key
        ), groups AS (
            SELECT DISTINCT w.award_key, LEFT(code.cpv_code, 4) AS cpv_prefix
            FROM awards w JOIN act_cpv_codes code ON code.act_id = w.id
            WHERE code.is_primary
        )
        SELECT g.cpv_prefix, COUNT(*) AS tenders, SUM(t.amount) AS value,
               -- The group's Greek name, from its 8-digit code (7220 → 72200000).
               (SELECT name.description_el FROM cpv_codes name
                 WHERE name.code = RPAD(g.cpv_prefix, 8, '0') LIMIT 1) AS label
        FROM groups g JOIN tenders t ON t.award_key = g.award_key
        GROUP BY g.cpv_prefix
        ORDER BY value DESC NULLS LAST, tenders DESC, g.cpv_prefix
        LIMIT :limit
    """), {**params, "limit": limit})).mappings().all()
    return [{"cpv_prefix": row["cpv_prefix"], "label": row["label"], "tenders": int(row["tenders"]), "value": row["value"]}
            for row in rows]


async def company_record(conn: AsyncConnection, company_id: str, scope: Scope | None = None, *,
                         limit: int = 8, buyer_limit: int | None = None,
                         breakdowns: bool = True) -> dict[str, Any]:
    """The tenders a company won: totals, and with `breakdowns` its buyers, CPV codes,
    regions (NUTS 2) and CPV group × region, each by tenders and the company's own
    amounts. A tender in two codes or regions counts in each. `buyer_limit` (default
    `limit`) lets a comparison see every buyer without every code."""
    scope = replace(scope or Scope(), supplier_id=company_id)
    ctes, params = award_ctes(scope)
    base = f"""
        {ctes}, per_act AS (
            SELECT w.id, w.award_key, w.process_id,
                   MAX({own_amount_sql("party", "w")}) AS amount
            FROM awards w
            JOIN act_parties party ON party.act_id = w.id
            WHERE party.entity_id = CAST(:company_id AS UUID) AND party.party_role IN ('SUPPLIER', 'CONTRACTOR')
            GROUP BY w.id, w.award_key, w.process_id
        ), won AS MATERIALIZED (
            SELECT t.award_key, t.process_id, t.amount, process.buyer_entity_id
            FROM (
                SELECT award_key, MAX(process_id::TEXT)::UUID AS process_id, SUM(amount) AS amount
                FROM per_act GROUP BY award_key
            ) t
            LEFT JOIN procurement_processes process ON process.id = t.process_id
        )"""
    parts = ["""
        SELECT 'total' AS kind, NULL::TEXT AS key, NULL::TEXT AS label, COUNT(*) AS tenders,
               SUM(amount) AS value, COUNT(DISTINCT buyer_entity_id) AS buyers, 0::BIGINT AS rank
        FROM won"""]
    if breakdowns:
        base += """, codes AS (
            SELECT DISTINCT won.award_key, code.cpv_code, code.is_primary
            FROM won JOIN awards w ON w.award_key = won.award_key
            JOIN act_cpv_codes code ON code.act_id = w.id
        ), places AS (
            -- Per tender through the indexes (see regions_breakdown).
            SELECT DISTINCT won.award_key, place.nuts2, place.region
            FROM won
            CROSS JOIN LATERAL (
                SELECT LEFT(UPPER(located.nuts_code), 4) AS nuts2,
                       COALESCE(located.region_name, UPPER(located.nuts_code)) AS region
                FROM procurement_acts placed
                JOIN act_locations located ON located.act_id = placed.id
                WHERE placed.process_id = won.process_id AND located.nuts_code IS NOT NULL
                OFFSET 0
            ) place
        )"""
        parts += ["""
        SELECT 'buyer', key, label, tenders, value, NULL, rank FROM (
            SELECT won.buyer_entity_id::TEXT AS key, COALESCE(MAX(buyer.canonical_name), 'Άγνωστος φορέας') AS label,
                   COUNT(*) AS tenders, SUM(won.amount) AS value,
                   ROW_NUMBER() OVER (ORDER BY SUM(won.amount) DESC NULLS LAST, COUNT(*) DESC, won.buyer_entity_id) AS rank
            FROM won LEFT JOIN entities buyer ON buyer.id = won.buyer_entity_id
            WHERE won.buyer_entity_id IS NOT NULL
            GROUP BY won.buyer_entity_id
        ) ranked WHERE rank <= :buyer_limit""", """
        SELECT 'cpv', key, key, tenders, value, NULL, rank FROM (
            SELECT codes.cpv_code AS key, COUNT(*) AS tenders, SUM(won.amount) AS value,
                   ROW_NUMBER() OVER (ORDER BY COUNT(*) DESC, SUM(won.amount) DESC NULLS LAST, codes.cpv_code) AS rank
            FROM codes JOIN won ON won.award_key = codes.award_key
            GROUP BY codes.cpv_code
        ) ranked WHERE rank <= :limit""", """
        SELECT 'region', key, key, tenders, value, NULL, rank FROM (
            SELECT nuts2 AS key, COUNT(DISTINCT places.award_key) AS tenders, SUM(won.amount) AS value,
                   ROW_NUMBER() OVER (ORDER BY COUNT(DISTINCT places.award_key) DESC, SUM(won.amount) DESC NULLS LAST,
                                      nuts2) AS rank
            FROM (SELECT DISTINCT award_key, nuts2 FROM places) places JOIN won ON won.award_key = places.award_key
            GROUP BY nuts2
        ) ranked WHERE rank <= :limit""", """
        SELECT 'cpv_region', key, label, tenders, value, NULL, rank FROM (
            SELECT LEFT(codes.cpv_code, 4) AS key, places.region AS label,
                   COUNT(DISTINCT won.award_key) AS tenders, SUM(won.amount) AS value,
                   ROW_NUMBER() OVER (ORDER BY SUM(won.amount) DESC NULLS LAST, COUNT(DISTINCT won.award_key) DESC,
                                      LEFT(codes.cpv_code, 4), places.region) AS rank
            FROM (SELECT DISTINCT award_key, LEFT(cpv_code, 4) AS cpv_code FROM codes WHERE is_primary) codes
            JOIN won ON won.award_key = codes.award_key
            LEFT JOIN places ON places.award_key = codes.award_key
            GROUP BY LEFT(codes.cpv_code, 4), places.region
        ) ranked WHERE rank <= 25"""]
    sql = base + "\n        UNION ALL".join(parts) + "\n        ORDER BY kind, rank"
    rows = (await conn.execute(sa.text(sql), {**params, "company_id": company_id, "limit": limit,
                                                "buyer_limit": buyer_limit or limit})).mappings().all()
    total = next(row for row in rows if row["kind"] == "total")

    def items(kind: str) -> list[dict[str, Any]]:
        return [{"key": row["key"], "label": row["label"], "tenders": int(row["tenders"]), "value": row["value"]}
                for row in rows if row["kind"] == kind]

    return {
        "tenders": int(total["tenders"] or 0), "value": total["value"], "buyers": int(total["buyers"] or 0),
        "by_buyer": items("buyer"), "by_cpv": items("cpv"), "by_region": items("region"),
        "by_cpv_region": items("cpv_region"),
    }
