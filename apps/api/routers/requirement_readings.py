"""The tender's participation terms, read by the AI model ("Can I bid?").

Opening a tender asks for a reading; the job worker does it in the
background (`services.intelligence.requirement_jobs`) and the page polls.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from itertools import repeat
from typing import Any, Literal

import sqlalchemy as sa
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.auth.jwt_verifier import AuthenticatedUser
from services.intelligence.requirement_jobs import load_reading, request_reading
from services.intelligence.requirement_reader import checklist_items
from services.product.tender_decision import load_requirements

from ..auth import get_current_user
from ..db import get_tenant_scoped_conn
from ..workspace import tenant_uuid

router = APIRouter(prefix="/v1/requirement-readings", tags=["requirement-readings"])

ReadingStatus = Literal["NONE", "QUEUED", "RUNNING", "READ", "NO_DOCUMENTS", "NO_MODEL", "FAILED"]


class TermCheck(BaseModel):
    """The term as the verdict counts it: confirmed by a review on the
    decision desk, settled by the company facts register, or still to confirm."""

    status: Literal["MET", "MISSING", "PARTIAL", "NOT_APPLICABLE", "UNREVIEWED"]
    by: Literal["REVIEW", "FACTS"] | None = None
    reason: str | None = None
    action: str | None = None
    facts: list[int] = []
    # The model thought the company meets it; a person has not confirmed it.
    suggested: str | None = None
    # Experience and staff terms: the term's key for confirming which facts
    # cover it, the facts likely to (those of the closest earlier answer
    # preselected), and the answer that settled it.
    term: str | None = None
    kind: str | None = None
    candidates: list[int] = []
    preselected: list[int] = []
    match: int | None = None


_STATUSES = {"MET", "MISSING", "PARTIAL", "NOT_APPLICABLE", "UNREVIEWED"}


class ReadingRequirement(BaseModel):
    kind: str
    requirement_type: str
    requirement: str
    threshold: str | None = None
    document_id: str | None = None
    document_title: str | None = None
    page_number: int | None = None
    quote: str
    quote_found: Literal["EXACT", "CLOSE", "MISSING"]
    company_status: Literal["MET", "NOT_MET", "UNKNOWN"]
    company_reason: str
    # Only one named company or product's holder can meet the term.
    reserved_to: str | None = None
    # A tender in lots: the lots the term is about (none: all), and how its
    # amount follows the lots chosen.
    lots: list[str] = []
    lot_rule: Literal["NONE", "SAME", "SHARE", "PER_LOT_SUM", "PER_LOT"] = "NONE"
    check: TermCheck | None = None


class ReadLot(BaseModel):
    """One lot as the reading lists it; a value only when its page prints it."""

    id: str
    title: str | None = None
    value_net: float | None = None
    value_gross: float | None = None
    document_id: str | None = None
    page_number: int | None = None


class LotChoice(BaseModel):
    lots: list[str]
    status: Literal["MET", "NOT_MET", "OPEN"]
    reasons: list[str] = []
    net: float | None = None
    gross: float | None = None


class LotPlanResponse(BaseModel):
    """Every combination of lots against the money terms that follow the
    lots chosen, and the sentence that says which to bid for."""

    max_lots: int | None = None
    combinations: list[LotChoice] = []
    sentence: str


class RequirementReadingResponse(BaseModel):
    process_id: str
    status: ReadingStatus
    # The tender has a ΚΗΜΔΗΣ notice to download, or documents already.
    can_read: bool
    reason: str | None = None
    requested_at: datetime | None = None
    finished_at: datetime | None = None
    pages_total: int = 0
    pages_read: int = 0
    model: str | None = None
    deadline: str | None = None
    award_criterion: str | None = None
    lots: str | None = None
    joint_bids: str | None = None
    participation_guarantee: str | None = None
    turnover: str | None = None
    lot_list: list[ReadLot] = []
    max_lots: int | None = None
    lot_plan: LotPlanResponse | None = None
    requirements: list[ReadingRequirement] = []
    error: str | None = None


_READABLE = sa.text(
    """
    SELECT EXISTS (
        SELECT 1 FROM procurement_acts a
        JOIN document_act_links link ON link.act_id = a.id
        WHERE a.process_id = CAST(:process_id AS UUID) AND a.is_current
    ) OR EXISTS (
        SELECT 1 FROM procurement_acts a
        JOIN source_records source ON source.id = a.source_record_id AND source.source_system = 'KHMDHS'
        WHERE a.process_id = CAST(:process_id AS UUID) AND a.is_current AND a.act_type = 'NOTICE'
          AND source.resource_type = 'notice'
    )
    """
)


async def _can_read(conn: AsyncConnection, process_id: uuid.UUID) -> bool:
    return bool((await conn.execute(_READABLE, {"process_id": str(process_id)})).scalar())


def term_checks(result: dict[str, Any], terms: list[dict[str, Any]]) -> list[TermCheck | None]:
    """Each read term's status in the verdict's checklist, in reading order.
    A term the workspace also entered by hand counts as that entry."""
    by_id = {str(term.get("id")): term for term in terms}
    by_place = {(term.get("title"), str(term.get("evidence_document_id")), term.get("evidence_page")): term
                for term in terms}
    checks: list[TermCheck | None] = []
    for item in checklist_items(result):
        term = by_id.get(item["id"]) or by_place.get(
            (item["title"], str(item["evidence_document_id"]), item["evidence_page"]))
        if term is None:
            checks.append(None)
            continue
        found = term.get("fact_check") or {}
        # A review whose proof no longer holds leaves the term open, with why.
        by = ("REVIEW" if term.get("review") and not term.get("problem")
              else "FACTS" if found and term["status"] != "UNREVIEWED" else None)
        checks.append(TermCheck(
            status=term["status"] if term["status"] in _STATUSES else "UNREVIEWED",
            by=by,
            reason=(term.get("review_reason") if by == "REVIEW"
                    else term.get("problem") or found.get("reason")),
            action=None if by == "REVIEW" else found.get("action"),
            facts=list(term.get("proof_ids") or found.get("facts") or []),
            suggested=term.get("suggested"),
            term=term.get("term"),
            kind=term.get("kind"),
            candidates=list(found.get("candidates") or []),
            preselected=list(found.get("preselected") or []),
            match=None if by == "REVIEW" else found.get("match"),
        ))
    return checks


def _lot_plan(plan: Any) -> LotPlanResponse | None:
    if plan is None:
        return None
    return LotPlanResponse(max_lots=plan.max_lots, sentence=plan.sentence, combinations=[
        LotChoice(lots=list(combo.lots), status=combo.status, reasons=list(combo.reasons),
                  net=None if combo.net is None else float(combo.net),
                  gross=None if combo.gross is None else float(combo.gross))
        for combo in plan.combinations
    ])


def reading_response(
    process_id: uuid.UUID, reading: dict[str, Any] | None, *, can_read: bool,
    terms: list[dict[str, Any]] | None = None,
) -> RequirementReadingResponse:
    if reading is None:
        return RequirementReadingResponse(process_id=str(process_id), status="NONE", can_read=can_read)
    result = reading.get("result") or {}
    return RequirementReadingResponse(
        process_id=str(process_id), status=reading["status"], can_read=can_read, reason=reading["reason"],
        requested_at=reading["requested_at"], finished_at=reading["finished_at"],
        pages_total=reading["pages_total"], pages_read=reading["pages_read"], model=reading["model"],
        error=reading["error"],
        **{key: result.get(key) for key in (
            "deadline", "award_criterion", "lots", "joint_bids", "participation_guarantee", "turnover",
        )},
        lot_list=[ReadLot(**{key: lot.get(key) for key in ReadLot.model_fields})
                  for lot in result.get("lot_list") or [] if str(lot.get("id") or "").strip()],
        max_lots=result.get("max_lots") if isinstance(result.get("max_lots"), int) else None,
        lot_plan=_lot_plan(getattr(terms, "lot_plan", None)),
        requirements=[
            ReadingRequirement(**item, check=check)
            for item, check in zip(
                result.get("requirements") or [],
                term_checks(result, terms) if terms is not None else repeat(None),
            )
        ],
    )


async def _terms(conn: AsyncConnection, tenant_id: uuid.UUID, process_id: uuid.UUID,
                 reading: dict[str, Any] | None) -> list[dict[str, Any]] | None:
    """The checklist the verdict uses, when there is a reading to match it to."""
    if not reading or reading["status"] != "READ" or not (reading.get("result") or {}).get("requirements"):
        return None
    return await load_requirements(conn, process_id=process_id, tenant_id=tenant_id)


@router.get("/{process_id}", response_model=RequirementReadingResponse)
async def get_requirement_reading(
    process_id: uuid.UUID,
    conn: AsyncConnection = Depends(get_tenant_scoped_conn),
    user: AuthenticatedUser = Depends(get_current_user),
) -> RequirementReadingResponse:
    tenant_id = tenant_uuid(user)
    reading = await load_reading(conn, tenant_id=tenant_id, process_id=process_id)
    return reading_response(process_id, reading, can_read=await _can_read(conn, process_id),
                            terms=await _terms(conn, tenant_id, process_id, reading))


@router.post("/{process_id}", response_model=RequirementReadingResponse)
async def ask_for_requirement_reading(
    process_id: uuid.UUID,
    conn: AsyncConnection = Depends(get_tenant_scoped_conn),
    user: AuthenticatedUser = Depends(get_current_user),
) -> RequirementReadingResponse:
    """Queue a reading unless a current one exists. Nothing to read: nothing queued."""
    tenant_id = tenant_uuid(user)
    can_read = await _can_read(conn, process_id)
    if not can_read:
        reading = await load_reading(conn, tenant_id=tenant_id, process_id=process_id)
        return reading_response(process_id, reading, can_read=False,
                                terms=await _terms(conn, tenant_id, process_id, reading))
    reading = await request_reading(conn, tenant_id=tenant_id, process_id=process_id)
    # Before the commit: the workspace scope lasts for the transaction.
    terms = await _terms(conn, tenant_id, process_id, reading)
    await conn.commit()
    return reading_response(process_id, reading, can_read=True, terms=terms)
