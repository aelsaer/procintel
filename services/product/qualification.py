"""Source-backed company evidence and per-lot human review."""

from datetime import date, datetime
from uuid import UUID
from typing import Literal
from zoneinfo import ZoneInfo
from hashlib import sha256
import json

import sqlalchemy as sa
from pydantic import Field, model_validator

from .bid_journal import Entry, Text, Money
from decimal import Decimal

from .fact_check import AI_READING, Budget, Context, check_term, numbers_on_page
from . import lots as lot_plans
from .proof import proof_ids, proof_problem
from .notices import notice_order, eligible_act_sql

ATHENS = ZoneInfo("Europe/Athens")


class Capability(Entry):
    kind: Literal["CAPABILITY"]
    category: Literal[
        "CERTIFICATE",
        "TURNOVER",
        "STAFF",
        "REFERENCE",
        "GUARANTEE",
        "INSURANCE",
        "REGISTRATION",
        "EQUIPMENT",
        "DECLARATION",
        "OTHER",
    ]
    title: Text
    value: Text
    valid_from: date
    expires: date | None = None
    amount_eur: Money | None = None
    period_year: int | None = Field(default=None, ge=1900, le=2200)
    available_hours: int | None = Field(default=None, ge=0, le=1000000)
    completed_on: date | None = None
    role: Text | None = None
    partner_id: UUID | None = None

    @model_validator(mode="after")
    def check_range(self):
        if self.expires and self.expires < self.valid_from:
            raise ValueError("Invalid evidence interval")
        if self.completed_on and self.completed_on > datetime.now(ATHENS).date():
            raise ValueError("Completion cannot be in the future")
        return self


class Review(Entry):
    kind: Literal["REVIEW"]
    term: Text
    status: Literal["MET", "PARTIAL", "MISSING", "NOT_APPLICABLE", "UNREVIEWED"]
    proof: int | None = Field(default=None, gt=0)
    rationale: Text
    additional_proofs: list[int] = Field(default_factory=list, max_length=100)
    minimum_eur: Money | None = None
    basis: Literal["EACH", "AVERAGE"] = "EACH"
    through_year: int | None = Field(default=None, ge=1900, le=2200)
    required_count: int = Field(default=1, ge=1, le=100)
    hours: int | None = Field(default=None, ge=1, le=1000000)
    since: date | None = None
    required_role: Text | None = None


def term_key(term):
    values = [
        str(term.get(k))
        for k in (
            "id",
            "title",
            "description",
            "mandatory",
            "requirement_type",
            "kind",
            "evidence_document_id",
            "evidence_page",
            "source_excerpt",
            "updated_at",
            "notice_version",
        )
    ]
    return sha256(json.dumps(values).encode()).hexdigest()[:20]


class Checklist(list):
    """The checklist; for a tender in lots, also which lots the company's
    confirmed facts let it bid for (services/product/lots.py)."""

    lot_plan: lot_plans.LotPlan | None = None


def matrix(terms, reviews, capabilities, context: Context | None = None):
    """Each term with its status. A manual review decides; without one, the
    company facts register may (`context`); otherwise the term stays to confirm.
    A money term that follows the lots chosen is checked for every combination."""
    checks = {r["payload"]["term"]: r for r in reviews if r["kind"] == "REVIEW"}
    valid = {c["seq"]: c for c in capabilities if c["valid"]}
    categories = {f["seq"]: f["category"] for f in context.facts} if context else {}
    result = Checklist()
    unreviewed = []
    for term in terms:
        item = dict(term, term=term_key(term))
        check = checks.get(item["term"])
        if item["mandatory"] and item["status"] in ("MET", "NOT_APPLICABLE"):
            # A draft or a model assessment is a suggestion until the reviewer cites evidence.
            item["suggested"] = item["status"]
            item["status"] = "UNREVIEWED"
        if check:
            review = check["payload"]
            item.update(
                status=review["status"],
                review_reason=review.get("rationale"),
                review_source=review.get("source"),
                reviewed_by=check["actor_id"],
                review=check["seq"],
            )
            if review["status"] == "MET":
                ids = proof_ids(review)
                problem = proof_problem(term, review, [valid.get(i, {}) for i in ids])
                if problem:
                    item.update(
                        status="UNREVIEWED",
                        expired=any(i not in valid for i in ids),
                        problem=problem,
                    )
                else:
                    item.update(
                        proof=review["proof"],
                        proof_ids=ids,
                        partner_id=valid[review["proof"]].get("partner_id"),
                        has_certificate=valid[review["proof"]]["category"]
                        == "CERTIFICATE",
                    )
            if review["status"] == "NOT_APPLICABLE":
                item["mandatory"] = False
        elif context is not None and item["status"] == "UNREVIEWED":
            unreviewed.append(item)
        result.append(item)
    if context is None:
        return result
    # Nobody has reviewed them: the confirmed company facts may settle them.
    result.lot_plan = lot_plans.plan(unreviewed, context) if context.lots else None
    by_lots = result.lot_plan.term_checks if result.lot_plan else {}
    for item in unreviewed:
        found = by_lots.get(item["term"]) or check_term(item, context)
        if found is None:
            continue
        item["fact_check"] = found.as_dict()
        if found.decided:
            item["status"] = found.status
        if found.status == "NOT_APPLICABLE":
            # As a review that says so: it does not concern the bid.
            item["mandatory"] = False
        if found.status == "MET" and found.facts:
            item.update(
                proof=found.facts[0],
                proof_ids=list(found.facts),
                has_certificate=categories.get(found.facts[0]) == "CERTIFICATE",
            )
    return result


_HORIZON = f"""
    SELECT GREATEST(CAST(:today AS date),
        (SELECT (submission_due_at AT TIME ZONE 'Europe/Athens')::date
         FROM bid_workspaces WHERE tenant_id=:tenant AND process_id=:process),
        (SELECT (a.submission_deadline AT TIME ZONE 'Europe/Athens')::date
         FROM procurement_acts a WHERE a.process_id=:process AND a.act_type IN ('NOTICE','TED_NOTICE')
         AND {eligible_act_sql("a")} ORDER BY {notice_order("a")} LIMIT 1))
"""


async def horizon(conn, key):
    """Evidence must hold through the submission deadline, even when the
    workspace has an earlier manual date."""
    today = datetime.now(ATHENS).date()
    return (await conn.execute(sa.text(_HORIZON), dict(key, today=today))).scalar() or today


def _iso(value):
    return value.isoformat() if value else None


async def evidence(conn, key, until=None):
    """The company's evidence: capabilities entered on a decision desk and the
    confirmed facts of the register (`register`). Each is `valid` when it holds
    from today through the deadline. A renewed fact supersedes the earlier one."""
    today = datetime.now(ATHENS).date()
    until = until or await horizon(conn, key)
    rows = (
        await conn.execute(
            sa.text("""
        SELECT DISTINCT ON (payload->>'category', lower(payload->>'title'),payload->>'partner_id',payload->>'period_year') seq,payload
        FROM bid_journal WHERE tenant_id=:tenant AND company_afm=:afm AND kind='CAPABILITY'
        ORDER BY payload->>'category', lower(payload->>'title'),payload->>'partner_id',payload->>'period_year', seq DESC
    """),
            key,
        )
    ).mappings()
    journal = [
        dict(
            r["payload"],
            seq=r["seq"],
            valid=(
                date.fromisoformat(r["payload"]["valid_from"]) <= today
                and (
                    not r["payload"]["expires"]
                    or date.fromisoformat(r["payload"]["expires"]) >= until
                )
            ),
        )
        for r in rows
    ]
    facts = (
        await conn.execute(
            sa.text("""
        SELECT DISTINCT ON (category, lower(title), period_year)
            seq, category, title, value, amount_eur, period_year, valid_from, expires, available_hours,
            completed_on, role, experience_years, share_pct, public_client, source, source_ref, source_url
        FROM company_facts WHERE tenant_id=:tenant AND company_afm=:afm AND status='CONFIRMED'
        ORDER BY category, lower(title), period_year, seq DESC
    """),
            key,
        )
    ).mappings()
    register = [
        dict(
            kind="CAPABILITY",
            category=f["category"],
            title=f["title"],
            value=f["value"],
            amount_eur=None if f["amount_eur"] is None else str(f["amount_eur"]),
            period_year=f["period_year"],
            valid_from=_iso(f["valid_from"]),
            expires=_iso(f["expires"]),
            available_hours=f["available_hours"],
            completed_on=_iso(f["completed_on"]),
            role=f["role"],
            experience_years=f["experience_years"],
            share_pct=None if f["share_pct"] is None else str(f["share_pct"]),
            public_client=f["public_client"],
            partner_id=None,
            # Where it is written: two facts from one source are one proof.
            source=f["source_url"] or f["source_ref"] or f"Στοιχεία εταιρείας #{f['seq']}",
            origin=f["source"],
            register=True,
            seq=f["seq"],
            valid=f["valid_from"] <= today and (f["expires"] is None or f["expires"] >= until),
        )
        for f in facts
    ]
    return journal + register


# Only amounts are checked against the page; the other checks read the term alone.
_AMOUNT_KINDS = {"TURNOVER", "GUARANTEE", "INSURANCE", "EXPERIENCE", None}


async def page_numbers(conn, terms):
    """The numbers printed on each page the read terms with an amount cite."""
    wanted = {
        (str(t["evidence_document_id"]), int(t["evidence_page"]))
        for t in terms
        if t.get("source") == AI_READING
        and t.get("kind") in _AMOUNT_KINDS
        and t.get("evidence_document_id")
        and t.get("evidence_page")
    }
    if not wanted:
        return {}
    documents, pages = zip(*sorted(wanted))
    rows = await conn.execute(
        sa.text("""
        SELECT page.document_id::text AS document_id, page.page_number, page.text
        FROM document_pages page
        JOIN unnest(CAST(:documents AS uuid[]), CAST(:pages AS integer[])) AS wanted(document_id, page_number)
          ON wanted.document_id = page.document_id AND wanted.page_number = page.page_number
    """),
        dict(documents=list(documents), pages=list(pages)),
    )
    return {(r.document_id, r.page_number): numbers_on_page(r.text) for r in rows}


_BUDGET = f"""
    SELECT NULLIF(a.amount_net, 0) AS net, NULLIF(a.amount_gross, 0) AS gross
    FROM procurement_acts a WHERE a.process_id=:process AND a.act_type IN ('NOTICE','TED_NOTICE')
      AND {eligible_act_sql("a")} ORDER BY {notice_order("a")} LIMIT 1
"""


async def budget(conn, key):
    """The tender's value as its notice gives it, for shares of the value."""
    row = (await conn.execute(sa.text(_BUDGET), key)).mappings().first()
    if not row or not (row["net"] or row["gross"]):
        return None
    return Budget(
        net=None if row["net"] is None else Decimal(str(row["net"])),
        gross=None if row["gross"] is None else Decimal(str(row["gross"])),
    )


async def scope(conn, process):
    """The tender's buyer and CPV: a term about "the subject of this contract"
    means the same only for the same buyer and CPV."""
    row = (await conn.execute(sa.text(
        "SELECT primary_cpv_code, buyer_entity_id FROM procurement_processes WHERE id=:process"
    ), dict(process=process))).mappings().first()
    cpv = (row["primary_cpv_code"] or "").split("-")[0].strip() if row else ""
    buyer = row["buyer_entity_id"] if row else None
    if not cpv or not buyer:
        return (f"@PROCESS:{process}",)
    return (f"@CPV:{cpv}", f"@BUYER:{buyer}")


async def confirmed_matches(conn, key):
    rows = await conn.execute(sa.text("""
        SELECT seq, kind, subject, facts, term_key, process_id, confirmed_at FROM fact_matches
        WHERE tenant_id=:tenant AND company_afm=:afm AND status='CONFIRMED' ORDER BY seq
    """), key)
    return [dict(r, subject=list(r["subject"]), facts=list(r["facts"])) for r in rows.mappings()]


_LOTS = """
    SELECT result->'lot_list' AS lot_list, result->'max_lots' AS max_lots FROM tender_requirement_readings
    WHERE tenant_id=:tenant AND process_id=:process AND status='READ' AND result IS NOT NULL
"""


async def read_lots(conn, key):
    """The tender's lots and the most one bidder may offer for, as the
    reading found them; nothing for one lot's own view."""
    if key["lot"] != "ALL":
        return (), None
    row = (await conn.execute(sa.text(_LOTS), key)).mappings().first()
    if not row:
        return (), None
    lots = lot_plans.lots_of(row["lot_list"] if isinstance(row["lot_list"], list) else None)
    most = row["max_lots"]
    return lots, most if lots and isinstance(most, int) and not isinstance(most, bool) and most >= 1 else None


async def qualify(conn, terms, tenant, process, lot):
    if not terms:
        return Checklist()
    key = dict(tenant=tenant, process=process, lot=lot)
    key["afm"] = (
        await conn.execute(
            sa.text(
                "SELECT company_afm FROM business_profiles WHERE tenant_id=:tenant"
            ),
            key,
        )
    ).scalar()
    reviews = (
        (
            await conn.execute(
                sa.text("""
        SELECT seq,kind,actor_id,payload FROM bid_journal WHERE tenant_id=:tenant AND company_afm=:afm
        AND process_id=:process AND lot=:lot AND kind='REVIEW' ORDER BY seq
    """),
                key,
            )
        )
        .mappings()
        .all()
    )
    until = await horizon(conn, key)
    library = await evidence(conn, key, until)
    lots, max_lots = await read_lots(conn, key)
    # The automatic check uses the register only. Capabilities entered on a
    # desk count when a reviewer cites them.
    context = Context(
        facts=[f for f in library if f.get("register")],
        horizon=until,
        page_numbers=await page_numbers(conn, terms),
        budget=await budget(conn, key),
        matches=await confirmed_matches(conn, key),
        scope=await scope(conn, process),
        lots=lots,
        max_lots=max_lots,
    )
    return matrix(terms, reviews, library, context)
