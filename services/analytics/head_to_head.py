"""Who beats whom (backlog W-07, W-08), from bidder lists in award decisions.

"X beat Y" needs two facts about one tender: both made an offer, and only X
won. The first comes from the award decision (process_participations, with
document, page and quote); the second from the official award or contract.

Tenders with several winners are split into lots, or won by a consortium. A
company without an award there may have bid for another lot, so those
tenders count as "met", never as a win or a loss. ΚΗΜΔΗΣ sometimes records
only one of the winners, so a decision whose text awards something to another
listed bidder counts the same way. Coverage is partial: most awards are
direct, and not every decision lists the bidders.
"""

from __future__ import annotations

import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

MIN_CONFIDENCE = 0.8
MIN_TENDERS_FOR_RATE = 5

# One row per tender with a bidder list and per company in it. A tender is the
# buyer plus the bidder list (bidder_lists.list_key): ΚΗΜΔΗΣ records each lot
# as its own award, so the winners of every award with that list count.
_FIELD_CTE = """
    listed AS (
        SELECT DISTINCT pp.process_id,
               COALESCE(p.buyer_entity_id::text || ':' || (pp.evidence->>'list_key'), pp.process_id::text) AS tender_key,
               pp.evidence->>'list_key' AS list_key
        FROM process_participations pp JOIN procurement_processes p ON p.id = pp.process_id
        WHERE pp.participation_role = 'BIDDER' AND pp.evidence_type = 'DOCUMENT_EXTRACTED'
          AND pp.confidence >= :min_confidence {listed_filter}
    ),
    lots AS (
        SELECT tender_key, process_id FROM listed
        UNION
        SELECT l.tender_key, sibling.process_id
        FROM listed l
        JOIN process_participations sibling ON sibling.evidence->>'list_key' = l.list_key
        JOIN procurement_processes p ON p.id = sibling.process_id
        WHERE p.buyer_entity_id::text || ':' || l.list_key = l.tender_key
    ),
    official AS (
        SELECT lots.tender_key, array_agg(DISTINCT party.entity_id) AS winners,
               max(COALESCE(a.decision_date, a.publication_date, a.submission_date)) AS awarded_on
        FROM lots
        JOIN procurement_acts a ON a.process_id = lots.process_id AND a.act_type IN ('AWARD', 'CONTRACT') AND a.is_current
        JOIN act_parties party ON party.act_id = a.id AND party.party_role IN ('SUPPLIER', 'CONTRACTOR')
        GROUP BY lots.tender_key
    ),
    shared AS (  -- the decision's own text awards something to a listed bidder without an official award
        SELECT DISTINCT lots.tender_key
        FROM lots
        JOIN process_participations pp ON pp.process_id = lots.process_id AND pp.participation_role = 'BIDDER'
        WHERE pp.evidence->>'awarded_in_text' = 'true'
    ),
    field AS (
        SELECT DISTINCT ON (l.tender_key, pp.entity_id)
               l.tender_key, pp.process_id, pp.entity_id, pp.entity_id = ANY(o.winners) AS won,
               cardinality(o.winners) = 1 AND l.tender_key NOT IN (SELECT tender_key FROM shared) AS single_winner,
               o.awarded_on, pp.document_id, pp.source_page,
               pp.evidence->>'quote' AS quote, COALESCE((pp.evidence->>'rejected')::boolean, FALSE) AS rejected, d.source_url
        FROM listed l
        JOIN process_participations pp ON pp.process_id = l.process_id
        JOIN official o ON o.tender_key = l.tender_key
        LEFT JOIN documents d ON d.id = pp.document_id
        WHERE pp.entity_id IS NOT NULL AND pp.evidence_type = 'DOCUMENT_EXTRACTED' AND pp.confidence >= :min_confidence
        ORDER BY l.tender_key, pp.entity_id, pp.confidence DESC, pp.process_id
    )
"""


def _outcome(*, won: bool, rival_won: bool, single_winner: bool) -> str:
    if single_winner:
        return "WON" if won else "LOST" if rival_won else "OTHER_WON"
    return "LOTS"


async def company_head_to_head(
    conn: AsyncConnection, entity_id: uuid.UUID, *, cpv_prefix: str | None = None, limit: int = 15, examples: int = 3,
) -> dict[str, Any]:
    """The company's record where bidders are known, and its rivals by tenders met."""
    cte = _FIELD_CTE.format(listed_filter="""
          AND pp.process_id IN (
              SELECT mine.process_id FROM process_participations mine
              WHERE mine.entity_id = :entity_id AND mine.evidence_type = 'DOCUMENT_EXTRACTED')""")
    rows = (await conn.execute(sa.text(
        f"""
        WITH {cte}
        SELECT mine.tender_key, mine.process_id, mine.won, mine.single_winner, mine.awarded_on, mine.rejected,
               rival.entity_id AS rival_id, rival.won AS rival_won, rival.rejected AS rival_rejected,
               rival_name.canonical_name AS rival_name, p.title, buyer.canonical_name AS buyer_name,
               p.buyer_entity_id, r.primary_cpv_code, rival.document_id, rival.source_page, rival.quote, rival.source_url
        FROM field mine
        JOIN procurement_processes p ON p.id = mine.process_id
        LEFT JOIN entities buyer ON buyer.id = p.buyer_entity_id
        LEFT JOIN process_rollups r ON r.process_id = mine.process_id
        LEFT JOIN field rival ON rival.tender_key = mine.tender_key AND rival.entity_id <> mine.entity_id
        LEFT JOIN entities rival_name ON rival_name.id = rival.entity_id
        WHERE mine.entity_id = :entity_id
          AND (CAST(:cpv AS text) IS NULL OR r.primary_cpv_code LIKE :cpv || '%')
        ORDER BY mine.awarded_on DESC NULLS LAST, mine.tender_key
        """
    ), {"entity_id": entity_id, "cpv": cpv_prefix, "min_confidence": MIN_CONFIDENCE})).mappings().all()

    tenders = {row["tender_key"]: row for row in rows}
    single = [row for row in tenders.values() if row["single_winner"]]
    won = sum(row["won"] for row in single)
    rivals: dict[uuid.UUID, dict[str, Any]] = {}
    for row in rows:
        if row["rival_id"] is None:
            continue
        rival = rivals.setdefault(row["rival_id"], {
            "company_id": row["rival_id"], "name": row["rival_name"], "met": 0, "won": 0, "lost": 0, "lots": 0,
            "other_won": 0, "last_met": None, "tenders": [],
        })
        outcome = _outcome(won=row["won"], rival_won=row["rival_won"], single_winner=row["single_winner"])
        rival["met"] += 1
        rival[{"WON": "won", "LOST": "lost", "OTHER_WON": "other_won", "LOTS": "lots"}[outcome]] += 1
        rival["last_met"] = max(filter(None, (rival["last_met"], row["awarded_on"])), default=None)
        if len(rival["tenders"]) < examples:
            rival["tenders"].append({
                "process_id": row["process_id"], "title": row["title"], "buyer_id": row["buyer_entity_id"],
                "buyer_name": row["buyer_name"], "awarded_on": row["awarded_on"], "cpv_code": row["primary_cpv_code"],
                "outcome": outcome, "rejected": row["rival_rejected"] if outcome == "WON" else row["rejected"],
                "document_id": row["document_id"], "page": row["source_page"], "quote": row["quote"],
                "source_url": row["source_url"],
            })
    ordered = sorted(
        rivals.values(), key=lambda r: (-(r["won"] + r["lost"]), -r["met"], str(r["name"] or "")),
    )
    return {
        "company_id": entity_id, "cpv_prefix": cpv_prefix,
        "tenders_with_bidders": len(tenders), "single_winner_tenders": len(single), "won": won,
        "lost": len(single) - won, "lot_tenders": len(tenders) - len(single),
        "win_rate_pct": round(100 * won / len(single)) if len(single) >= MIN_TENDERS_FOR_RATE else None,
        "min_tenders_for_rate": MIN_TENDERS_FOR_RATE,
        "rivals": ordered[:limit], "rivals_total": len(ordered),
    }


async def market_head_to_head(
    conn: AsyncConnection, *, cpv_prefix: str, nuts: str | None = None, limit: int = 15,
) -> dict[str, Any]:
    """Who beat whom in one CPV market: winner and losing bidder pairs, and
    how the market's bidders fare when they are known to have bid."""
    cte = _FIELD_CTE.format(listed_filter="""
          AND pp.process_id IN (
              SELECT r.process_id FROM process_rollups r
              WHERE r.primary_cpv_code LIKE :cpv || '%'
                AND (CAST(:nuts AS text) IS NULL OR r.nuts_code LIKE :nuts || '%'))""")
    params = {"cpv": cpv_prefix, "nuts": nuts, "min_confidence": MIN_CONFIDENCE, "limit": limit}
    pairs = (await conn.execute(sa.text(
        f"""
        WITH {cte}
        SELECT w.entity_id AS winner_id, wn.canonical_name AS winner_name, l.entity_id AS loser_id,
               ln.canonical_name AS loser_name, count(*) AS times, max(w.awarded_on) AS last_on,
               (array_agg(w.process_id ORDER BY w.awarded_on DESC NULLS LAST))[1] AS last_process_id
        FROM field w
        JOIN field l ON l.tender_key = w.tender_key AND l.entity_id <> w.entity_id AND NOT l.won
        JOIN entities wn ON wn.id = w.entity_id JOIN entities ln ON ln.id = l.entity_id
        WHERE w.won AND w.single_winner
        GROUP BY 1, 2, 3, 4 ORDER BY times DESC, last_on DESC NULLS LAST, winner_name, loser_name LIMIT :limit
        """
    ), params)).mappings().all()
    bidders = (await conn.execute(sa.text(
        f"""
        WITH {cte}
        SELECT f.entity_id AS company_id, e.canonical_name AS name, count(*) AS offers,
               count(*) FILTER (WHERE f.won) AS won
        FROM field f JOIN entities e ON e.id = f.entity_id
        WHERE f.single_winner GROUP BY 1, 2 ORDER BY offers DESC, won DESC, name LIMIT :limit
        """
    ), params)).mappings().all()
    tenders = (await conn.execute(sa.text(
        f"WITH {cte} SELECT count(DISTINCT tender_key) AS n, count(DISTINCT tender_key) FILTER (WHERE single_winner) AS single FROM field"
    ), {key: value for key, value in params.items() if key != "limit"})).one()
    return {
        "cpv_prefix": cpv_prefix, "nuts": nuts, "tenders_with_bidders": tenders.n, "single_winner_tenders": tenders.single,
        "pairs": [dict(row) for row in pairs], "bidders": [dict(row) for row in bidders],
    }
