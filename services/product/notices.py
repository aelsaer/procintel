"""Canonical effective notice, official lot IDs and version-bound route checks."""

from typing import Literal
from hashlib import sha256
import json
import sqlalchemy as sa
from services.analytics.quality_gate import eligible_act_sql
from .bid_journal import Entry


def notice_order(alias):
    if alias not in ("a", "notice", "act"):
        raise ValueError("Invalid notice alias")
    return f"""({alias}.act_type IN ('NOTICE','TED_NOTICE')) DESC,
        ({alias}.act_type IN ('REQUEST','APPROVED_REQUEST')) DESC,
        COALESCE({alias}.publication_date,{alias}.submission_date,{alias}.decision_date) DESC NULLS LAST,
        (SELECT max(i.value_normalized) FROM act_identifiers i WHERE i.act_id={alias}.id
         AND i.scheme='ADAM') DESC NULLS LAST,{alias}.id"""


class AccessReview(Entry):
    kind: Literal["ACCESS"]
    check: Literal["INVITATION", "FRAMEWORK", "JOINT"]
    status: Literal["CONFIRMED", "REFUSED", "UNKNOWN"]


async def scope_info(conn, key):
    # A missing explicit allocation on a completion means review, never a guess about a lot.
    acts = (
        (
            await conn.execute(
                sa.text(f"""
      SELECT a.id,a.title,a.act_type,COALESCE(a.decision_date,a.publication_date,a.submission_date,CURRENT_DATE)<=CURRENT_DATE AS effective,a.procedure_type,a.agreement_type,a.submission_deadline,a.updated_at,
             a.source_details->>'cancelled'='true' AS cancelled,
             ARRAY(SELECT DISTINCT btrim(l.source_lot_id) FROM procurement_lots l
                 WHERE l.act_id=a.id AND nullif(btrim(l.source_lot_id),'') IS NOT NULL ORDER BY 1) AS lots
      FROM procurement_acts a WHERE a.process_id=:process AND {eligible_act_sql("a")}
      ORDER BY {notice_order("a")}
    """),
                key,
            )
        )
        .mappings()
        .all()
    )
    notices = [a for a in acts if a["act_type"] in ("NOTICE", "TED_NOTICE")]
    latest = notices[0] if notices else {}
    ids = sorted(latest.get("lots") or [])
    selected = key["lot"]
    named = selected != "ALL"
    completed = [
        a
        for a in acts
        if a["effective"] and a["act_type"] in ("AWARD", "CONTRACT", "PAYMENT")
    ]
    unknown = named and any(not a["lots"] for a in completed)
    closed = any(not named or selected in a["lots"] for a in completed)
    if ids and not named:
        closed = all(any(lot in a["lots"] for a in completed) for lot in ids)
    files = (
        (
            await conn.execute(
                sa.text("""
      SELECT DISTINCT d.id,d.title,d.source_url,d.created_at,d.sha256,d.text_extraction_status,d.page_count FROM documents d
      JOIN document_act_links l ON l.document_id=d.id JOIN procurement_acts a ON a.id=l.act_id
      WHERE a.process_id=:process AND a.is_current AND a.act_type IN ('NOTICE','TED_NOTICE','REQUEST','APPROVED_REQUEST')
      ORDER BY d.id
    """),
                key,
            )
        )
        .mappings()
        .all()
    )
    basis = [
        dict(a)
        for a in acts
        if a["act_type"] not in ("AWARD", "CONTRACT", "PAYMENT")
        or not named
        or not a["lots"]
        or selected in a["lots"]
    ]
    version = sha256(
        json.dumps(
            [basis, [dict(d) for d in files]], sort_keys=True, default=str
        ).encode()
    ).hexdigest()
    issues = []
    sources = [
        dict(
            id=a["id"],
            title=a["title"],
            kind=a["act_type"],
            observed=a["updated_at"],
            lots=a["lots"],
        )
        for a in acts
    ]

    if (ids and selected not in ids) or (latest and named and not ids):
        issues.append("Επιλέξτε τμήμα της τελευταίας διακήρυξης.")
    if unknown:
        issues.append("Ελέγξτε σε ποιο τμήμα αφορά η πράξη ολοκλήρωσης.")
    return dict(
        acts=sources,
        lots=ids,
        version=version,
        issues=issues,
        closed=closed,
        files=files,
        cancelled=bool(latest.get("cancelled")),
        notice=latest.get("id"),
        deadline=latest.get("submission_deadline"),
        title=latest.get("title"),
        procedure=latest.get("procedure_type"),
        agreement=latest.get("agreement_type"),
    )


async def access_checks(conn, key, version):
    """The owner's answers for this version of the notice: the decision desk's
    access reviews and the invitation marked on the tender page or the list
    (services/product/tender_marks.py). Both are numbered from the journal's
    sequence, so the later one wins."""
    data = (
        (
            await conn.execute(
                sa.text("""
      SELECT DISTINCT ON (access_check) access_check, status FROM (
        SELECT payload->>'check' AS access_check, payload->>'status' AS status, seq FROM bid_journal
        WHERE tenant_id=:tenant AND company_afm=:afm AND process_id=:process AND lot=:lot
          AND kind='ACCESS' AND payload->>'version'=:version
        UNION ALL
        SELECT 'INVITATION', status, seq FROM tender_marks
        WHERE tenant_id=:tenant AND company_afm=:afm AND process_id=:process AND lot=:lot
          AND kind='INVITATION' AND version=:version
      ) answers ORDER BY access_check, seq DESC
    """),
                dict(key, version=version),
            )
        )
        .mappings()
        .all()
    )
    return {d["access_check"]: d["status"] for d in data}


def open_lot_sql(alias):
    if alias not in ("open_process", "notice"):
        raise ValueError("Invalid process alias")
    notice = "open_process.notice_id" if alias == "open_process" else "notice.id"
    return f"""EXISTS (
        SELECT 1 FROM procurement_lots offer_lot
        WHERE offer_lot.act_id={notice} AND nullif(btrim(offer_lot.source_lot_id),'') IS NOT NULL
        AND NOT EXISTS (
            SELECT 1 FROM procurement_acts done JOIN procurement_lots won ON won.act_id=done.id
            WHERE done.process_id={alias}.process_id AND done.act_type IN ('AWARD','CONTRACT','PAYMENT')
            AND {eligible_act_sql("done")}
            AND btrim(won.source_lot_id)=btrim(offer_lot.source_lot_id)
        )
    )"""


def stale_advice_sql(alias):
    if alias not in ("stored", "v"):
        raise ValueError("Invalid verdict alias")
    return f"""({alias}.verdict IN ('GO','GO_WITH_PARTNER') AND (
        {alias}.computed_at::date < CURRENT_DATE OR EXISTS (
          SELECT 1 FROM procurement_acts changed WHERE changed.process_id={alias}.process_id AND (
             changed.updated_at>{alias}.computed_at OR changed.created_at>{alias}.computed_at OR
             EXISTS (SELECT 1 FROM document_act_links link WHERE link.act_id=changed.id AND link.created_at>{alias}.computed_at)
          )
        )
    ))"""
