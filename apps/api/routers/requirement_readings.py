"""The tender's participation terms, read by the AI model ("Can I bid?").

Opening a tender asks for a reading; the job worker does it in the
background (`services.intelligence.requirement_jobs`) and the page polls.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

import sqlalchemy as sa
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.auth.jwt_verifier import AuthenticatedUser
from services.intelligence.requirement_jobs import load_reading, request_reading

from ..auth import get_current_user
from ..db import get_tenant_scoped_conn
from ..workspace import tenant_uuid

router = APIRouter(prefix="/v1/requirement-readings", tags=["requirement-readings"])

ReadingStatus = Literal["NONE", "QUEUED", "RUNNING", "READ", "NO_DOCUMENTS", "NO_MODEL", "FAILED"]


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


def reading_response(process_id: uuid.UUID, reading: dict[str, Any] | None, *, can_read: bool) -> RequirementReadingResponse:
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
        requirements=[ReadingRequirement(**item) for item in result.get("requirements") or []],
    )


@router.get("/{process_id}", response_model=RequirementReadingResponse)
async def get_requirement_reading(
    process_id: uuid.UUID,
    conn: AsyncConnection = Depends(get_tenant_scoped_conn),
    user: AuthenticatedUser = Depends(get_current_user),
) -> RequirementReadingResponse:
    reading = await load_reading(conn, tenant_id=tenant_uuid(user), process_id=process_id)
    return reading_response(process_id, reading, can_read=await _can_read(conn, process_id))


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
        return reading_response(process_id, reading, can_read=False)
    reading = await request_reading(conn, tenant_id=tenant_id, process_id=process_id)
    await conn.commit()
    return reading_response(process_id, reading, can_read=True)
