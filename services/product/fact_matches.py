"""The owner's answers to experience and staff terms: which register facts
cover a term. See `experience.py` for how an answer settles terms."""

from __future__ import annotations

import uuid
from typing import Any

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from .company_facts import FactError
from .experience import CATEGORIES, KINDS, subject
from .qualification import scope
from .tender_decision import load_requirements

MAX_REQUIREMENT = 2000


class NewMatch(BaseModel):
    """The facts that cover one term of one tender, as the owner picked them."""

    model_config = ConfigDict(extra="forbid")
    process_id: uuid.UUID
    lot: str = Field(default="ALL", min_length=1, max_length=100)
    # The term as the checklist identifies it (`term_key`).
    term: str = Field(min_length=1, max_length=100)
    facts: list[int] = Field(min_length=1, max_length=50)

    @field_validator("facts")
    @classmethod
    def distinct(cls, facts: list[int]) -> list[int]:
        return list(dict.fromkeys(facts))


_COLUMNS = """m.seq, m.kind, m.requirement, m.facts, m.process_id, m.term_key, m.status, m.confirmed_at,
    m.retired_at, p.title AS tender_title"""


async def list_matches(conn: AsyncConnection, tenant: uuid.UUID, afm: str) -> list[dict[str, Any]]:
    rows = await conn.execute(sa.text(f"""
        SELECT {_COLUMNS} FROM fact_matches m LEFT JOIN procurement_processes p ON p.id = m.process_id
        WHERE m.tenant_id = :tenant AND m.company_afm = :afm AND m.status = 'CONFIRMED'
        ORDER BY m.confirmed_at DESC, m.seq DESC
    """), {"tenant": tenant, "afm": afm})
    return [dict(row, facts=list(row["facts"])) for row in rows.mappings()]


async def confirm_match(
    conn: AsyncConnection, tenant: uuid.UUID, afm: str, actor: uuid.UUID, new: NewMatch,
) -> dict[str, Any]:
    """Record the answer. The term is read again from the tender, never taken
    from the request, so the words kept are the tender's own."""
    terms = await load_requirements(conn, process_id=new.process_id, tenant_id=tenant, lot=new.lot)
    term = next((item for item in terms if item.get("term") == new.term), None)
    if term is None:
        raise FactError(404, "Ο όρος δεν βρέθηκε στον διαγωνισμό· ανανεώστε τη σελίδα.")
    if term.get("kind") not in KINDS:
        raise FactError(422, "Μόνο όροι εμπειρίας και ομάδας έργου καλύπτονται έτσι.")
    found = (await conn.execute(sa.text("""
        SELECT seq, category FROM company_facts
        WHERE tenant_id = :tenant AND company_afm = :afm AND status = 'CONFIRMED' AND seq = ANY(:facts)
    """), {"tenant": tenant, "afm": afm, "facts": new.facts})).mappings().all()
    known = {row["seq"]: row["category"] for row in found}
    unknown = [seq for seq in new.facts if seq not in known]
    if unknown:
        raise FactError(422, "Δεν είναι επιβεβαιωμένα στοιχεία της εταιρείας: #" + ", #".join(map(str, unknown)))
    other = [seq for seq in new.facts if known[seq] not in CATEGORIES]
    if other:
        raise FactError(422, "Επιλέξτε έργα ή στελέχη: #" + ", #".join(map(str, other)))
    words = sorted(subject(term, await scope(conn, new.process_id))) or [f"@TERM:{new.term}"]
    requirement = " — ".join(str(part) for part in (term.get("description") or term.get("title"),
                                                    term.get("threshold")) if part)[:MAX_REQUIREMENT]
    seq = (await conn.execute(sa.text("""
        INSERT INTO fact_matches (tenant_id, company_afm, kind, subject, requirement, process_id, term_key, facts,
            confirmed_by)
        VALUES (:tenant, :afm, :kind, :subject, :requirement, :process, :term, :facts, :actor)
        RETURNING seq
    """), {"tenant": tenant, "afm": afm, "kind": term["kind"], "subject": words,
           "requirement": requirement or term["kind"], "process": new.process_id, "term": new.term,
           "facts": new.facts, "actor": actor})).scalar_one()
    return {"seq": seq, "kind": term["kind"], "requirement": requirement, "facts": new.facts}


async def retire_match(conn: AsyncConnection, tenant: uuid.UUID, afm: str, actor: uuid.UUID, seq: int
                       ) -> dict[str, Any]:
    row = (await conn.execute(sa.text("""
        UPDATE fact_matches SET status = 'RETIRED', retired_by = :actor, retired_at = clock_timestamp()
        WHERE tenant_id = :tenant AND company_afm = :afm AND seq = :seq AND status = 'CONFIRMED'
        RETURNING seq, kind, requirement, facts
    """), {"tenant": tenant, "afm": afm, "actor": actor, "seq": seq})).mappings().first()
    if row is None:
        raise FactError(404, "Δεν βρέθηκε επιβεβαίωση σε ισχύ.")
    return dict(row, facts=list(row["facts"]))
