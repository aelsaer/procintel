"""The owner's answers on a tender page or in the list, without a bid workspace.

Each answer is kept (services/product/tender_marks.py), the tender is decided
again at once and the list's stored verdict is replaced, so the list and the
page agree as soon as the answer is given.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.auth.jwt_verifier import AuthenticatedUser
from packages.domain.tables import audit_log
from services.product import tender_marks
from services.product.notices import scope_info
from services.product.tender_decision import decide_tender, load_requirements, load_tender, store_verdict
from services.product.tender_marks import InvitationMark, OverrideMark, Withdrawal

from ..auth import get_current_user, require_role
from ..db import get_tenant_scoped_conn
from ..workspace import ensure_workspace_user, tenant_uuid
from .bid_reports import MarkState, VerdictResponse, verdict_response

router = APIRouter(prefix="/v1/tender-marks", tags=["bids"])
Connection = Annotated[AsyncConnection, Depends(get_tenant_scoped_conn)]
Reader = Annotated[AuthenticatedUser, Depends(get_current_user)]
Writer = Annotated[AuthenticatedUser, Depends(require_role("OWNER", "ADMIN", "BID_MANAGER", "ANALYST"))]


async def _key(conn: AsyncConnection, user: AuthenticatedUser, process_id: uuid.UUID, lot: str) -> dict[str, Any]:
    key = dict(tenant=tenant_uuid(user), process=process_id, lot=lot.strip())
    if not (await conn.execute(sa.text("SELECT 1 FROM procurement_processes WHERE id=:process"), key)).scalar():
        raise HTTPException(404, "Δεν βρέθηκε ο διαγωνισμός.")
    key["afm"] = (await conn.execute(
        sa.text("SELECT company_afm FROM business_profiles WHERE tenant_id=:tenant"), key,
    )).scalar()
    if not key["afm"]:
        raise HTTPException(409, "Συμπληρώστε το ΑΦΜ της εταιρείας στο προφίλ.")
    info = await scope_info(conn, key)
    if key["lot"] != "ALL" and key["lot"] not in info["lots"]:
        raise HTTPException(409, "Επιλέξτε τμήμα της τελευταίας διακήρυξης.")
    key["version"] = info["version"]
    return key


async def _current(conn: AsyncConnection, key: dict[str, Any]):
    tender = await load_tender(conn, process_id=key["process"], tenant_id=key["tenant"])
    if tender is None:
        raise HTTPException(404, "Δεν βρέθηκε ο διαγωνισμός.")
    requirements = await load_requirements(conn, process_id=key["process"], tenant_id=key["tenant"], lot=key["lot"])
    verdict, _ = await decide_tender(
        conn, tender=tender, requirements=requirements, process_id=key["process"], tenant_id=key["tenant"],
        lot=key["lot"],
    )
    return verdict


async def _answer(conn: AsyncConnection, key: dict[str, Any], actor: uuid.UUID, action: str,
                  details: dict[str, Any]) -> VerdictResponse:
    await conn.execute(audit_log.insert().values(
        id=uuid.uuid4(), tenant_id=key["tenant"], actor_user_id=actor, action=action, object_type="tender_mark",
        object_id=None, details=jsonable_encoder({"process_id": key["process"], "lot": key["lot"], **details}),
    ))
    # The list holds one verdict per tender, the one for the whole tender.
    if key["lot"] == "ALL":
        verdict = await store_verdict(conn, key["tenant"], key["process"])
    else:
        verdict = await _current(conn, key)
    # The request's transaction commits when it ends (get_tenant_scoped_conn).
    marks = await tender_marks.state(conn, key, key["version"])
    return verdict_response(key["process"], verdict, marks)


@router.get("/{process_id}", response_model=MarkState)
async def marks(process_id: uuid.UUID, conn: Connection, user: Reader,
                lot: str = Query("ALL", min_length=1, max_length=80)) -> MarkState:
    key = await _key(conn, user, process_id, lot)
    return MarkState(**await tender_marks.state(conn, key, key["version"]))


@router.post("/{process_id}/invitation", response_model=VerdictResponse)
async def mark_invitation(process_id: uuid.UUID, mark: InvitationMark, conn: Connection,
                          user: Writer) -> VerdictResponse:
    key = await _key(conn, user, process_id, mark.lot)
    actor = await ensure_workspace_user(conn, user)
    seq, _ = await tender_marks.add(conn, key, actor, kind="INVITATION", status=mark.status, version=key["version"])
    return await _answer(conn, key, actor, "tender_mark.invitation", {"seq": seq, "status": mark.status})


@router.post("/{process_id}/override", response_model=VerdictResponse)
async def override(process_id: uuid.UUID, mark: OverrideMark, conn: Connection, user: Writer) -> VerdictResponse:
    key = await _key(conn, user, process_id, mark.lot)
    verdict = await _current(conn, key)
    if verdict.overridable is None:
        raise HTTPException(409, "Η εκτίμηση δεν βασίζεται στις πιθανότητες: δεν παρακάμπτεται.")
    actor = await ensure_workspace_user(conn, user)
    seq, _ = await tender_marks.add(
        conn, key, actor, kind="OVERRIDE", status="ACTIVE", rule=verdict.overridable, reason=mark.reason,
    )
    return await _answer(conn, key, actor, "tender_mark.override", {"seq": seq, "rule": verdict.overridable})


@router.post("/{process_id}/override/withdraw", response_model=VerdictResponse)
async def withdraw(process_id: uuid.UUID, mark: Withdrawal, conn: Connection, user: Writer) -> VerdictResponse:
    key = await _key(conn, user, process_id, mark.lot)
    active = await tender_marks.active_override(conn, key)
    if active is None:
        raise HTTPException(409, "Δεν υπάρχει παράκαμψη σε ισχύ.")
    actor = await ensure_workspace_user(conn, user)
    seq, _ = await tender_marks.add(conn, key, actor, kind="OVERRIDE", status="WITHDRAWN", rule=active["rule"])
    return await _answer(conn, key, actor, "tender_mark.override_withdrawn", {"seq": seq, "replaces": active["seq"]})
