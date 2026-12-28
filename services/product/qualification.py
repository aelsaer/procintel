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


def matrix(terms, reviews, capabilities):
    checks = {r["payload"]["term"]: r for r in reviews if r["kind"] == "REVIEW"}
    valid = {c["seq"]: c for c in capabilities if c["valid"]}
    result = []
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
        result.append(item)
    return result


async def evidence(conn, key):
    today = datetime.now(ATHENS).date()
    # Check through the submission deadline, even when the workspace has
    # an earlier manual date. A renewed fact supersedes the earlier one.
    rows = (
        await conn.execute(
            sa.text(f"""
        SELECT DISTINCT ON (payload->>'category', lower(payload->>'title'),payload->>'partner_id',payload->>'period_year') seq,payload,
        GREATEST(:today, (SELECT (submission_due_at AT TIME ZONE 'Europe/Athens')::date
                     FROM bid_workspaces WHERE tenant_id=:tenant AND process_id=:process),
                     (SELECT (a.submission_deadline AT TIME ZONE 'Europe/Athens')::date
                      FROM procurement_acts a WHERE a.process_id=:process AND a.act_type IN ('NOTICE','TED_NOTICE')
                      AND {eligible_act_sql("a")} ORDER BY {notice_order("a")} LIMIT 1)) AS horizon
        FROM bid_journal WHERE tenant_id=:tenant AND company_afm=:afm AND kind='CAPABILITY'
        ORDER BY payload->>'category', lower(payload->>'title'),payload->>'partner_id',payload->>'period_year', seq DESC
    """),
            dict(key, today=today),
        )
    ).mappings()
    return [
        dict(
            r["payload"],
            seq=r["seq"],
            valid=(
                date.fromisoformat(r["payload"]["valid_from"]) <= today
                and (
                    not r["payload"]["expires"]
                    or date.fromisoformat(r["payload"]["expires"]) >= r["horizon"]
                )
            ),
        )
        for r in rows
    ]


async def qualify(conn, terms, tenant, process, lot):
    if not terms:
        return []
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
    return matrix(terms, reviews, await evidence(conn, key) if reviews else [])
