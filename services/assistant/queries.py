"""Market answers for the assistant, all on the shared scope in
`services.analytics.market_scope`, so every answer counts tenders the same way."""

from __future__ import annotations

import datetime as dt
import re
import uuid
from dataclasses import replace
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from services.analytics.market_scope import (
    AFM_SQL, ORIGINAL, PLAUSIBLE_AMOUNT, Scope, award_ctes, place_sql, taxonomy_ctes,
)
from services.analytics.quality_gate import eligible_act_sql
from services.analytics.top_suppliers import COUNT, VALUE, public_row
from services.search_index.lexical import normalize_lexical_text, query_concept_pattern, stem_lexical_token

ADAM_RE = re.compile(r"^\d{2}(REQ|PROC|AWRD|SYMV|PAY)[0-9A-Z]{6,}$", re.IGNORECASE)
AFM_RE = re.compile(r"^\d{9}$")


def _ordering(order: str, count: str, value: str) -> str:
    return f"{value} DESC NULLS LAST, {count} DESC" if order == VALUE else f"{count} DESC, {value} DESC NULLS LAST"


async def top_buyers(conn: AsyncConnection, scope: Scope, *, order: str = COUNT, limit: int = 15) -> list[dict[str, Any]]:
    """Buyers ranked by tenders awarded in scope (or by value), with how many suppliers won them."""
    ctes, params = award_ctes(scope)
    ordering = _ordering(order, "tenders", "recorded_value")
    rows = (await conn.execute(sa.text(f"""
        {ctes}, per_tender AS (
            SELECT process.buyer_entity_id AS buyer_id, w.award_key,
                   SUM(COALESCE(w.amount_net, w.amount_gross)) AS amount
            FROM awards w JOIN procurement_processes process ON process.id = w.process_id
            WHERE process.buyer_entity_id IS NOT NULL
            GROUP BY process.buyer_entity_id, w.award_key
        ), ranked AS (
            SELECT buyer_id, COUNT(*) AS tenders, SUM(amount) AS recorded_value
            FROM per_tender GROUP BY buyer_id ORDER BY {ordering} LIMIT :limit
        ), suppliers AS (
            SELECT t.buyer_id, COUNT(DISTINCT party.entity_id) AS suppliers
            FROM per_tender t
            JOIN awards w ON w.award_key = t.award_key
            JOIN act_parties party ON party.act_id = w.id
            WHERE t.buyer_id IN (SELECT buyer_id FROM ranked)
              AND party.party_role IN ('SUPPLIER', 'CONTRACTOR') AND party.entity_id IS NOT NULL
            GROUP BY t.buyer_id
        )
        SELECT r.buyer_id, e.canonical_name AS buyer_name, r.tenders, r.recorded_value,
               COALESCE(s.suppliers, 0) AS suppliers, {AFM_SQL.format(entity="r.buyer_id")} AS afm
        FROM ranked r JOIN entities e ON e.id = r.buyer_id LEFT JOIN suppliers s ON s.buyer_id = r.buyer_id
        ORDER BY {ordering}, e.canonical_name
    """), {**params, "limit": limit})).mappings().all()
    return [
        {"buyer_id": str(row["buyer_id"]), "buyer_name": row["buyer_name"], "afm": row["afm"],
         "tenders": int(row["tenders"]), "recorded_value": row["recorded_value"], "suppliers": int(row["suppliers"])}
        for row in rows
    ]


async def company_buyers(conn: AsyncConnection, company_id: str, scope: Scope | None = None, *,
                         limit: int = 10) -> dict[str, Any]:
    """The tenders a company won and the buyers they came from, counted as the supplier
    rankings count: one per tender, the company's own amounts, the latest version of each
    contract, payment orders left out."""
    scope = replace(scope or Scope(), supplier_id=company_id)
    ctes, params = award_ctes(scope)
    rows = (await conn.execute(sa.text(f"""
        {ctes}, per_act AS (
            SELECT w.id, w.award_key, w.process_id,
                   MAX(COALESCE(CASE WHEN party.amount <= {PLAUSIBLE_AMOUNT} THEN party.amount END,
                                w.amount_net, w.amount_gross)) AS amount
            FROM awards w
            JOIN act_parties party ON party.act_id = w.id
            WHERE party.entity_id = CAST(:company_id AS UUID) AND party.party_role IN ('SUPPLIER', 'CONTRACTOR')
            GROUP BY w.id, w.award_key, w.process_id
        ), per_tender AS (
            SELECT award_key, MAX(process_id::TEXT) AS process_id, SUM(amount) AS amount
            FROM per_act GROUP BY award_key
        )
        SELECT process.buyer_entity_id AS buyer_id, MAX(e.canonical_name) AS buyer_name,
               COUNT(*) AS tenders, SUM(t.amount) AS recorded_value,
               SUM(COUNT(*)) OVER () AS all_tenders, SUM(SUM(t.amount)) OVER () AS all_value,
               COUNT(process.buyer_entity_id) OVER () AS all_buyers
        FROM per_tender t
        LEFT JOIN procurement_processes process ON process.id = CAST(t.process_id AS UUID)
        LEFT JOIN entities e ON e.id = process.buyer_entity_id
        GROUP BY process.buyer_entity_id
        ORDER BY process.buyer_entity_id IS NULL, tenders DESC, recorded_value DESC NULLS LAST, buyer_name
        LIMIT :limit
    """), {**params, "company_id": company_id, "limit": limit})).mappings().all()
    first = rows[0] if rows else {}
    return {
        "tenders": int(first.get("all_tenders") or 0),
        "recorded_value": first.get("all_value"),
        "buyers": int(first.get("all_buyers") or 0),
        "rows": [{"buyer_id": str(row["buyer_id"]), "buyer_name": row["buyer_name"], "tenders": int(row["tenders"]),
                  "recorded_value": row["recorded_value"]} for row in rows if row["buyer_id"]],
    }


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


async def regions_breakdown(conn: AsyncConnection, scope: Scope, *, limit: int = 13) -> list[dict[str, Any]]:
    """Tenders in scope per region (NUTS 2), with each region's centre for the map.
    A tender carried out in two regions counts in both."""
    ctes, params = award_ctes(scope)
    rows = (await conn.execute(sa.text(f"""
        {ctes}, tenders AS (
            SELECT w.award_key, w.process_id, SUM(COALESCE(w.amount_net, w.amount_gross)) AS amount
            FROM awards w WHERE w.process_id IS NOT NULL GROUP BY w.award_key, w.process_id
        ), placed AS (
            -- Per tender through the indexes: joined the other way round, Postgres reads
            -- all 3.5 million locations first (45 s for the whole IT field).
            SELECT DISTINCT t.award_key, t.amount, located.nuts2
            FROM tenders t
            CROSS JOIN LATERAL (
                SELECT LEFT(UPPER(place.nuts_code), 4) AS nuts2
                FROM procurement_acts placed_act
                JOIN act_locations place ON place.act_id = placed_act.id
                WHERE placed_act.process_id = t.process_id
                  AND UPPER(place.nuts_code) ~ '^EL[0-9A-Z][0-9A-Z]'
                OFFSET 0
            ) located
        )
        SELECT p.nuts2, area.name_el AS region, COUNT(*) AS tenders, SUM(p.amount) AS recorded_value,
               ST_Y(ST_Centroid(area.geom)) AS latitude, ST_X(ST_Centroid(area.geom)) AS longitude
        FROM placed p LEFT JOIN nuts_areas area ON area.code = p.nuts2
        GROUP BY p.nuts2, area.name_el, area.geom
        ORDER BY tenders DESC LIMIT :limit
    """), {**params, "limit": limit})).mappings().all()
    return [
        {"nuts_code": row["nuts2"], "region": row["region"] or row["nuts2"], "tenders": int(row["tenders"]),
         "recorded_value": row["recorded_value"], "latitude": row["latitude"], "longitude": row["longitude"]}
        for row in rows
    ]


async def contract_changes(conn: AsyncConnection, scope: Scope, *, limit: int = 10) -> dict[str, Any]:
    """How often contracts in scope were amended and by how much, with the largest increases."""
    ctes, params = award_ctes(scope, versions=ORIGINAL)
    base = f"""
        {ctes}, changed AS (
            SELECT w.id AS act_id, w.process_id, m.amendment_count, m.original_value, m.current_value,
                   m.value_uplift_ratio
            FROM awards w JOIN contract_modification_stats m ON m.contract_act_id = w.id
            WHERE w.act_type = 'CONTRACT'
        )"""
    stats = (await conn.execute(sa.text(base + """
        SELECT (SELECT COUNT(*) FROM awards WHERE act_type = 'CONTRACT') AS contracts,
               COUNT(*) FILTER (WHERE amendment_count > 0) AS amended,
               COUNT(*) FILTER (WHERE value_uplift_ratio > 0) AS increased,
               COUNT(*) FILTER (WHERE value_uplift_ratio >= 0.2) AS increased_20pct,
               COUNT(*) FILTER (WHERE value_uplift_ratio >= 0.5) AS increased_50pct,
               COUNT(*) FILTER (WHERE value_uplift_ratio < 0) AS decreased
        FROM changed
    """), params)).mappings().first()
    top = (await conn.execute(sa.text(base + """
        SELECT c.process_id, act.title, buyer.canonical_name AS buyer_name, c.amendment_count,
               c.original_value, c.current_value, ROUND(100 * c.value_uplift_ratio, 1) AS increase_pct
        FROM changed c
        JOIN procurement_acts act ON act.id = c.act_id
        LEFT JOIN procurement_processes process ON process.id = c.process_id
        LEFT JOIN entities buyer ON buyer.id = process.buyer_entity_id
        WHERE c.value_uplift_ratio > 0
        ORDER BY c.value_uplift_ratio DESC, c.current_value DESC NULLS LAST
        LIMIT :limit
    """), {**params, "limit": limit})).mappings().all()
    contracts = int(stats["contracts"] or 0) if stats else 0
    summary = {key: int(stats[key] or 0) for key in ("amended", "increased", "increased_20pct",
                                                     "increased_50pct", "decreased")} if stats else {}
    if contracts:
        summary["amended_pct"] = round(100 * summary["amended"] / contracts, 1)
        summary["increased_20pct_share_pct"] = round(100 * summary["increased_20pct"] / contracts, 1)
    return {
        "contracts": contracts,
        **summary,
        "largest_increases": [
            {"process_id": str(row["process_id"]) if row["process_id"] else None, "title": row["title"],
             "buyer_name": row["buyer_name"], "amendments": int(row["amendment_count"]),
             "original_value": row["original_value"], "current_value": row["current_value"],
             "increase_pct": float(row["increase_pct"])}
            for row in top
        ],
    }


async def open_tenders(
    conn: AsyncConnection,
    *,
    tenant_id: uuid.UUID,
    scope: Scope | None,
    within_days: int | None,
    verdict: str | None,
    limit: int = 15,
) -> dict[str, Any]:
    """Tenders still open for offers (`rows`, at most `limit`) and how many there are (`total`).
    With a subject, every open notice in it; without one, the workspace's scored tenders
    and their bid-or-skip verdicts."""
    params: dict[str, Any] = {"tenant_id": str(tenant_id), "limit": limit, "verdict": verdict,
                              "within_days": within_days}
    window = """
        AND notice.submission_deadline >= now()
        AND (CAST(:within_days AS INT) IS NULL
             OR notice.submission_deadline < now() + make_interval(days => CAST(:within_days AS INT)))"""
    if scope is not None and (scope.has_taxonomy or scope.nuts_code or scope.municipality_like or scope.buyer_id):
        taxonomy, condition, taxonomy_params = taxonomy_ctes(scope)
        places, place_params = place_sql(scope)
        params.update(taxonomy_params)
        params.update(place_params)
        sql = f"""
            WITH {taxonomy}, notices AS (
                SELECT DISTINCT ON (a.process_id) a.process_id, a.submission_deadline AS deadline,
                       COALESCE(a.amount_net, a.amount_gross) AS amount
                FROM procurement_acts a
                WHERE a.act_type IN ('NOTICE', 'TED_NOTICE') AND a.process_id IS NOT NULL
                  {condition}{places}
                  AND {eligible_act_sql("a")}
                  {window.replace("notice.", "a.")}
                ORDER BY a.process_id, a.submission_deadline DESC
            )
            SELECT n.process_id, process.title, buyer.canonical_name AS buyer_name, buyer.id AS buyer_id,
                   COALESCE(process.estimated_value, n.amount) AS budget, n.deadline,
                   verdict.verdict, verdict.headline, COUNT(*) OVER () AS total
            FROM notices n
            JOIN procurement_processes process ON process.id = n.process_id
            LEFT JOIN entities buyer ON buyer.id = process.buyer_entity_id
            LEFT JOIN tender_verdicts verdict
              ON verdict.process_id = n.process_id AND verdict.tenant_id = CAST(:tenant_id AS UUID)
            WHERE CAST(:verdict AS TEXT) IS NULL OR verdict.verdict = CAST(:verdict AS TEXT)
            ORDER BY n.deadline, process.title
            LIMIT :limit
        """
    else:
        sql = f"""
            SELECT verdict.process_id, process.title, buyer.canonical_name AS buyer_name, buyer.id AS buyer_id,
                   COALESCE(process.estimated_value, notice.amount) AS budget, notice.deadline,
                   verdict.verdict, verdict.headline, COUNT(*) OVER () AS total
            FROM tender_verdicts verdict
            JOIN procurement_processes process ON process.id = verdict.process_id
            LEFT JOIN entities buyer ON buyer.id = process.buyer_entity_id
            JOIN LATERAL (
                SELECT notice.submission_deadline AS deadline,
                       COALESCE(notice.amount_net, notice.amount_gross) AS amount
                FROM procurement_acts notice
                WHERE notice.process_id = verdict.process_id AND notice.is_current
                  AND notice.act_type IN ('NOTICE', 'TED_NOTICE')
                  {window}
                ORDER BY notice.submission_deadline DESC LIMIT 1
            ) notice ON TRUE
            WHERE verdict.tenant_id = CAST(:tenant_id AS UUID)
              AND (CAST(:verdict AS TEXT) IS NULL OR verdict.verdict = CAST(:verdict AS TEXT))
            ORDER BY CASE verdict.verdict WHEN 'GO' THEN 0 WHEN 'CONSIDER' THEN 1 ELSE 2 END, notice.deadline
            LIMIT :limit
        """
    rows = (await conn.execute(sa.text(sql), params)).mappings().all()
    return {
        "total": int(rows[0]["total"]) if rows else 0,
        "rows": [
            {"process_id": str(row["process_id"]), "title": row["title"], "buyer_name": row["buyer_name"],
             "buyer_id": str(row["buyer_id"]) if row["buyer_id"] else None, "budget": row["budget"],
             "deadline": row["deadline"].date().isoformat() if row["deadline"] else None,
             "verdict": row["verdict"], "headline": row["headline"]}
            for row in rows
        ],
    }


def _name_query(text: str) -> str:
    return normalize_lexical_text(text).upper()


async def find_entities(conn: AsyncConnection, text: str, *, kind: str, limit: int = 5) -> list[dict[str, Any]]:
    """Buyers (kind BUYER) or companies (kind COMPANY) by ΑΦΜ, id or name, the busiest first
    among equally close names. Sole traders keep their counts but not their name."""
    entity_type = "PUBLIC_ORGANIZATION" if kind == "BUYER" else "COMPANY"
    value = text.strip()
    if AFM_RE.match(value):
        where, params = (
            "e.id IN (SELECT i.entity_id FROM entity_identifiers i WHERE i.scheme = 'AFM' "
            "AND i.value_normalized = :value AND i.is_current)", {"value": value},
        )
        rank = exact = "1.0"
    elif _is_uuid(value):
        where, params, rank, exact = "e.id = CAST(:value AS UUID)", {"value": value}, "1.0", "1.0"
    else:
        query = _name_query(value)
        if len(query) < 3:
            return []
        where, params = ":query <% e.normalized_name", {"query": query}
        # word_similarity finds the words inside a longer name; similarity prefers the
        # name itself ("ΔΗΜΟΣ ΑΘΗΝΑΙΩΝ" over "ΔΗΜΟΣ ΑΘΗΝΑΙΩΝ ΑΝΩΝΥΜΗ ΑΝΑΠΤΥΞΙΑΚΗ ΕΤΑΙΡΕΙΑ ...").
        rank = "word_similarity(:query, e.normalized_name)"
        exact = "similarity(:query, e.normalized_name)"
    activity = (
        "(SELECT COUNT(*) FROM procurement_processes p WHERE p.buyer_entity_id = e.id)"
        if kind == "BUYER"
        else "(SELECT COUNT(*) FROM act_parties party WHERE party.entity_id = e.id "
        "AND party.party_role IN ('SUPPLIER', 'CONTRACTOR'))"
    )
    rows = (await conn.execute(sa.text(f"""
        WITH candidates AS (
            SELECT e.id, e.canonical_name, {rank} AS closeness, {exact} AS exactness
            FROM entities e
            WHERE e.merged_into_id IS NULL AND e.entity_type = :entity_type AND {where}
            ORDER BY closeness DESC, exactness DESC LIMIT 25
        )
        SELECT c.id, c.canonical_name, c.closeness, c.exactness, {activity.replace("e.id", "c.id")} AS activity,
               {AFM_SQL.format(entity="c.id")} AS afm,
               (SELECT s.legal_form FROM entity_company_snapshots s WHERE s.entity_id = c.id AND s.is_current
                ORDER BY s.observed_at DESC NULLS LAST LIMIT 1) AS legal_form
        FROM candidates c
        ORDER BY ROUND(c.closeness::NUMERIC, 1) DESC, ROUND(c.exactness::NUMERIC, 1) DESC, activity DESC,
                 c.canonical_name
        LIMIT :limit
    """), {**params, "entity_type": entity_type, "limit": limit})).mappings().all()
    found = []
    for row in rows:
        item = {"id": str(row["id"]), "name": row["canonical_name"], "afm": row["afm"],
                "activity": int(row["activity"]), "closeness": round(float(row["closeness"]), 2),
                "exactness": round(float(row["exactness"]), 2)}
        if kind == "COMPANY":
            shown = public_row({"entity_id": row["id"], "canonical_name": row["canonical_name"], "afm": row["afm"],
                                "contracts": row["activity"], "legal_form": row["legal_form"]})
            item.update(name=shown["canonical_name"], afm=shown["afm"], sole_trader=shown["sole_trader"])
            if shown["sole_trader"]:
                item["id"] = None
        found.append(item)
    return found


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


async def find_tenders(conn: AsyncConnection, text: str, *, limit: int = 5) -> list[dict[str, Any]]:
    """Tenders by id, ΑΔΑΜ or title words: open ones first, then the most recent."""
    value = text.strip()
    params: dict[str, Any] = {"limit": limit}
    if _is_uuid(value):
        acts = "SELECT a.id, a.process_id FROM procurement_acts a WHERE a.process_id = CAST(:value AS UUID)"
        params["value"] = value
    elif ADAM_RE.match(value):
        acts = """SELECT a.id, a.process_id FROM procurement_acts a
                  JOIN act_identifiers i ON i.act_id = a.id
                  WHERE i.scheme = 'ADAM' AND i.value_normalized = :value"""
        params["value"] = value.upper()
    else:
        pattern = query_concept_pattern(value)
        stems = [stem_lexical_token(token) for token in normalize_lexical_text(value).split() if len(token) > 3]
        if not pattern or not stems:
            return []
        likes = ""
        for index, stem in enumerate(stems[:6]):
            params[f"stem_{index}"] = f"%{stem}%"
            likes += f" AND procintel_normalize_lexical(a.title) LIKE :stem_{index}"
        params["pattern"] = pattern
        acts = f"""SELECT a.id, a.process_id FROM procurement_acts a
                   WHERE a.process_id IS NOT NULL {likes}
                     AND procintel_normalize_lexical(a.title) ~* :pattern"""
    rows = (await conn.execute(sa.text(f"""
        WITH matched AS MATERIALIZED ({acts} LIMIT 2000), processes AS (
            SELECT m.process_id,
                   MAX(a.submission_deadline) FILTER (WHERE a.act_type IN ('NOTICE', 'TED_NOTICE')) AS deadline,
                   MAX(COALESCE(a.publication_date, a.submission_date, a.decision_date)) AS latest
            FROM matched m JOIN procurement_acts a ON a.process_id = m.process_id
            WHERE m.process_id IS NOT NULL
            GROUP BY m.process_id
        )
        SELECT p.process_id, process.title, buyer.canonical_name AS buyer_name, p.deadline, p.latest
        FROM processes p
        JOIN procurement_processes process ON process.id = p.process_id
        LEFT JOIN entities buyer ON buyer.id = process.buyer_entity_id
        ORDER BY (p.deadline >= now()) DESC NULLS LAST, p.latest DESC NULLS LAST
        LIMIT :limit
    """), params)).mappings().all()
    return [
        {"process_id": str(row["process_id"]), "title": row["title"], "buyer_name": row["buyer_name"],
         "deadline": row["deadline"].date().isoformat() if row["deadline"] else None,
         "latest_act": row["latest"].isoformat() if isinstance(row["latest"], dt.date) else None,
         "open": bool(row["deadline"] and row["deadline"] >= dt.datetime.now(dt.timezone.utc))}
        for row in rows
    ]
