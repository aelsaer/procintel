"""An award can confirm a winner. Missing supplier data never proves a loss."""

from sqlalchemy import text
from services.analytics.quality_gate import eligible_act_sql


async def award_evidence(conn, key):
    result = (
        (
            await conn.execute(
                text(f"""
        SELECT DISTINCT a.id,a.source_record_id,coalesce(a.decision_date,a.publication_date) AS day,
          COALESCE(btrim(l.source_lot_id),'ALL') AS lot,p.entity_id,i.value_normalized AS afm,a.amount_net
        FROM procurement_acts a JOIN act_parties p ON p.act_id=a.id AND p.party_role IN ('SUPPLIER','CONTRACTOR')
        LEFT JOIN procurement_lots l ON l.id=p.lot_id AND l.process_id=a.process_id
        LEFT JOIN entity_identifiers i ON i.entity_id=p.entity_id AND i.scheme='AFM' AND i.is_current
        WHERE a.process_id=:process AND a.act_type='AWARD' AND {eligible_act_sql("a")}
          AND coalesce(a.decision_date,a.publication_date)<=CURRENT_DATE
          AND coalesce(a.source_details->>'cancelled','false')<>'true'
          AND coalesce(btrim(l.source_lot_id),'ALL')=:lot
        ORDER BY day,a.id
    """),
                key,
            )
        )
        .mappings()
        .all()
    )
    return [dict(r, ours=r["afm"] == key["afm"]) for r in result]


def reconcile(awards, outcome):
    if any(a["ours"] for a in awards):
        if not outcome:
            return "CHECK_WIN"
        return "MATCH" if outcome["result"] == "WON" else "CONFLICT"
    if outcome and outcome["result"] == "WON" and awards:
        return "VERIFY_CONSORTIUM"
    return "UNKNOWN"
