"""Market answers for the assistant, all on the shared scope in
`services.analytics.market_scope`, so every answer counts tenders the same way."""

from __future__ import annotations

import datetime as dt
import re
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from services.analytics.market_scope import AFM_SQL, ORIGINAL, Scope, award_ctes, place_sql, taxonomy_ctes
from services.analytics.records import company_record, cpv_mix, market_summary  # noqa: F401 - shared with the pages
from services.analytics.quality_gate import eligible_act_sql
from services.product.notices import notice_order,stale_advice_sql,open_lot_sql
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
    from services.product.verdict import DEFAULT_THRESHOLDS

    params["days"]=DEFAULT_THRESHOLDS.min_days_to_prepare
    scoped = scope is not None and (scope.has_taxonomy or scope.nuts_code or scope.municipality_like or scope.buyer_id)
    taxonomy, condition, places = "", "", ""
    if scoped:
        taxonomy, condition, taxonomy_params = taxonomy_ctes(scope)
        places, place_params = place_sql(scope)
        params.update(taxonomy_params)
        params.update(place_params)
        taxonomy += ","
    candidates = ("SELECT DISTINCT a.process_id FROM procurement_acts a "
                  "WHERE a.process_id IS NOT NULL AND a.act_type IN ('NOTICE','TED_NOTICE') "
                  +condition+places if scoped else
                  "SELECT process_id FROM tender_verdicts WHERE tenant_id=CAST(:tenant_id AS uuid)")
    sql=f"""
        WITH {taxonomy} matched AS ({candidates}), selected AS (
         SELECT m.process_id,process.title,buyer.canonical_name AS buyer_name,buyer.id AS buyer_id,
                COALESCE(process.estimated_value,notice.amount_net,notice.amount_gross) AS budget,
                notice.submission_deadline AS deadline,
                CASE WHEN v.verdict IN ('GO','GO_WITH_PARTNER')
                    AND notice.submission_deadline < now()+make_interval(days=>:days)
                    THEN 'CONSIDER' WHEN {stale_advice_sql("v")} THEN 'CONSIDER' ELSE v.verdict END AS verdict,
                CASE WHEN v.verdict IN ('GO','GO_WITH_PARTNER')
                    AND notice.submission_deadline < now()+make_interval(days=>:days)
                    THEN 'Λίγος χρόνος για την προσφορά.' WHEN {stale_advice_sql('v')} THEN 'Ελέγξτε την τρέχουσα έκδοση και τα τεκμήρια.' ELSE v.headline END AS headline
         FROM matched m JOIN procurement_processes process ON process.id=m.process_id
         LEFT JOIN entities buyer ON buyer.id=process.buyer_entity_id
         LEFT JOIN tender_verdicts v ON v.process_id=m.process_id AND v.tenant_id=CAST(:tenant_id AS uuid)
         JOIN LATERAL (
           SELECT a.* FROM procurement_acts a WHERE a.process_id=m.process_id
             AND a.act_type IN ('NOTICE','TED_NOTICE','REQUEST','APPROVED_REQUEST')
             AND {eligible_act_sql('a')} ORDER BY {notice_order('a')} LIMIT 1
         ) notice ON TRUE
         WHERE (notice.submission_deadline>now() OR
                 (v.verdict IN ('WATCH','CHECK_INVITATION') AND notice.submission_deadline IS NULL
                     AND CAST(:verdict AS text) IN ('WATCH','CHECK_INVITATION')))
              AND (NOT EXISTS (SELECT 1 FROM procurement_acts done WHERE done.process_id=m.process_id AND done.act_type IN ('AWARD','CONTRACT','PAYMENT')
                  AND {eligible_act_sql("done")} AND coalesce(done.decision_date,done.publication_date,done.submission_date,CURRENT_DATE)<=CURRENT_DATE)
                  OR {open_lot_sql("notice")})
              AND (CAST(:within_days AS int) IS NULL OR notice.submission_deadline<now()+make_interval(days=>CAST(:within_days AS int)))
        )
        SELECT *,count(*) OVER () AS total FROM selected
        WHERE CAST(:verdict AS text) IS NULL OR selected.verdict=CAST(:verdict AS text)
        ORDER BY CASE selected.verdict WHEN 'GO' THEN 0 WHEN 'CONSIDER' THEN 1 ELSE 2 END, deadline,process_id LIMIT :limit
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


# A word names a buyer when few buyer names hold it: «Περιστερίου» does, «Δήμου» does not.
NAMING_WORD_BUYERS = 100


async def _buyer_and_title_acts(conn: AsyncConnection, value: str) -> tuple[str, dict[str, Any]] | None:
    """«συντήρηση λογισμικού του Δήμου Περιστερίου»: the buyers that the naming words
    point to, and each word in the title of one of their tenders or in the buyer's name."""
    tokens = [token for token in normalize_lexical_text(value).split() if len(token) > 3]
    stems = list(dict.fromkeys(stem_lexical_token(token) for token in tokens))[:8]
    if len(stems) < 2:
        return None
    rows = (await conn.execute(sa.text("""
        WITH candidates AS MATERIALIZED (
            SELECT e.id, procintel_normalize_lexical(e.canonical_name) AS name
            FROM entities e
            WHERE e.normalized_name ILIKE ANY(CAST(:likes AS TEXT[])) AND e.merged_into_id IS NULL
              AND EXISTS (SELECT 1 FROM procurement_processes p WHERE p.buyer_entity_id = e.id)
        )
        SELECT stem, COUNT(*) AS buyers, (ARRAY_AGG(c.id))[1:CAST(:most AS INT)] AS ids
        FROM unnest(CAST(:stems AS TEXT[])) stem
        JOIN candidates c ON c.name LIKE '%' || stem || '%'
        GROUP BY stem
    """), {"stems": stems, "likes": [f"%{stem}%" for stem in stems], "most": NAMING_WORD_BUYERS})).all()
    buyers = sorted({buyer for row in rows if row.buyers <= NAMING_WORD_BUYERS for buyer in row.ids}, key=str)
    if not buyers:
        return None
    return """SELECT a.id, a.process_id FROM procurement_acts a
              JOIN procurement_processes bought ON bought.id = a.process_id
              JOIN entities buyer ON buyer.id = bought.buyer_entity_id
              WHERE bought.buyer_entity_id = ANY(:buyers)
                AND procintel_normalize_lexical(a.title) || ' ' || procintel_normalize_lexical(buyer.canonical_name)
                    LIKE ALL(CAST(:likes AS TEXT[]))""", {"buyers": buyers, "likes": [f"%{stem}%" for stem in stems]}


async def find_tenders(conn: AsyncConnection, text: str, *, limit: int = 5) -> list[dict[str, Any]]:
    """Tenders by id, ΑΔΑΜ, title words or title and buyer words: open ones first, then
    the most recent."""
    value = text.strip()
    params: dict[str, Any] = {"limit": limit}
    rows = await _tenders(conn, value, params)
    if not rows and not _is_uuid(value) and not ADAM_RE.match(value):
        found = await _buyer_and_title_acts(conn, value)
        if found:
            rows = await _matched_tenders(conn, found[0], {**found[1], "limit": limit})
    return [
        {"process_id": str(row["process_id"]), "title": row["title"], "buyer_name": row["buyer_name"],
         "deadline": row["deadline"].date().isoformat() if row["deadline"] else None,
         "latest_act": row["latest"].isoformat() if isinstance(row["latest"], dt.date) else None,
         "open": bool(row["deadline"] and row["deadline"] >= dt.datetime.now(dt.timezone.utc))}
        for row in rows
    ]


async def _tenders(conn: AsyncConnection, value: str, params: dict[str, Any]) -> list[Any]:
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
    return await _matched_tenders(conn, acts, params)


async def _matched_tenders(conn: AsyncConnection, acts: str, params: dict[str, Any]) -> list[Any]:
    return (await conn.execute(sa.text(f"""
        WITH matched AS MATERIALIZED ({acts} LIMIT 2000), processes AS (
            SELECT m.process_id,
                   (array_agg(a.submission_deadline ORDER BY {notice_order("a")}) FILTER (WHERE a.act_type IN ('NOTICE','TED_NOTICE') AND {eligible_act_sql("a")}))[1] AS deadline,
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
