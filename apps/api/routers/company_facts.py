"""The company facts register: list, suggest from public records, add, confirm,
retire; and the owner's matches of experience and staff terms to its facts."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.auth.jwt_verifier import AuthenticatedUser
from packages.domain.tables import audit_log, opportunity_score_jobs
from services.analytics.scoring_worker import process_scoring_job_by_tenant
from services.product import company_facts as register
from services.product.company_facts import Confirmation, FactError, NewFact
from services.product import fact_matches
from services.product.fact_matches import NewMatch

from ..auth import get_current_user, require_role
from ..db import get_tenant_scoped_conn
from ..workspace import ensure_workspace_user, tenant_uuid

router = APIRouter(prefix="/v1/company-facts", tags=["workspace"])
Connection = Annotated[AsyncConnection, Depends(get_tenant_scoped_conn)]
Reader = Annotated[AuthenticatedUser, Depends(get_current_user)]
Writer = Annotated[AuthenticatedUser, Depends(require_role("OWNER", "ADMIN", "BID_MANAGER", "ANALYST"))]


class Fact(BaseModel):
    seq: int
    category: str
    title: str
    value: str
    amount_eur: Decimal | None = None
    period_year: int | None = None
    valid_from: date
    expires: date | None = None
    available_hours: int | None = None
    completed_on: date | None = None
    role: str | None = None
    experience_years: int | None = None
    share_pct: Decimal | None = None
    public_client: bool | None = None
    status: str
    source: str
    source_ref: str | None = None
    source_url: str | None = None
    note: str | None = None
    created_at: datetime
    confirmed_at: datetime | None = None
    retired_at: datetime | None = None
    # In force today. The checks of each tender look at its submission deadline.
    in_force: bool


class Register(BaseModel):
    company_afm: str
    suggested: int
    confirmed: int
    facts: list[Fact]


class Changed(BaseModel):
    seq: int
    status: str


class Suggested(BaseModel):
    added: int
    seqs: list[int]


class Match(BaseModel):
    seq: int
    kind: str
    requirement: str
    facts: list[int]
    process_id: uuid.UUID
    tender_title: str | None = None
    confirmed_at: datetime


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seqs: list[int] = Field(min_length=1, max_length=200)


async def _scope(conn: AsyncConnection, user: AuthenticatedUser) -> tuple[uuid.UUID, str]:
    tenant = tenant_uuid(user)
    afm = await register.company_afm(conn, tenant)
    if not afm:
        raise HTTPException(409, "Συμπληρώστε το ΑΦΜ της εταιρείας στο προφίλ.")
    return tenant, afm


async def _audit(conn: AsyncConnection, tenant: uuid.UUID, actor: uuid.UUID, action: str, details: dict[str, Any],
                 object_type: str = "company_fact") -> None:
    await conn.execute(audit_log.insert().values(
        id=uuid.uuid4(), tenant_id=tenant, actor_user_id=actor, action=action,
        object_type=object_type, object_id=None, details=jsonable_encoder(details),
    ))


async def _rescore(conn: AsyncConnection, tenant: uuid.UUID) -> None:
    """A confirmed fact counts in every tender: the stored verdicts are gone
    (the table's trigger) and the workspace's tenders are checked again."""
    now = datetime.now(timezone.utc)
    await conn.execute(
        pg_insert(opportunity_score_jobs)
        .values(tenant_id=tenant, status="QUEUED", reason="COMPANY_FACTS_CHANGED", requested_at=now)
        .on_conflict_do_update(
            index_elements=[opportunity_score_jobs.c.tenant_id],
            set_={"status": "QUEUED", "reason": "COMPANY_FACTS_CHANGED", "requested_at": now, "error": None},
        )
    )


def _details(fact: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return dict(seq=fact["seq"], category=fact["category"], title=fact["title"], source=fact["source"], **extra)


@router.get("", response_model=Register)
async def list_facts(conn: Connection, user: Reader, retired: bool = Query(False)) -> Register:
    tenant, afm = await _scope(conn, user)
    facts = await register.list_facts(conn, tenant, afm, retired=retired)
    return Register(
        company_afm=afm,
        suggested=sum(fact["status"] == "SUGGESTED" for fact in facts),
        confirmed=sum(fact["status"] == "CONFIRMED" for fact in facts),
        facts=[Fact(**fact) for fact in facts],
    )


@router.post("/suggest", response_model=Suggested)
async def suggest(conn: Connection, user: Writer) -> Suggested:
    """Suggestions do not count until confirmed, so the verdicts stay as they are."""
    tenant, afm = await _scope(conn, user)
    actor = await ensure_workspace_user(conn, user)
    seqs = await register.suggest(conn, tenant, afm)
    await _audit(conn, tenant, actor, "company_fact.suggested", {"seqs": seqs})
    return Suggested(added=len(seqs), seqs=seqs)


@router.post("", status_code=201, response_model=Changed)
async def create(fact: NewFact, conn: Connection, user: Writer, background_tasks: BackgroundTasks) -> Changed:
    tenant, afm = await _scope(conn, user)
    actor = await ensure_workspace_user(conn, user)
    seq = await register.create(conn, tenant, afm, actor, fact)
    await _audit(conn, tenant, actor, "company_fact.created",
                 dict(seq=seq, category=fact.category, title=fact.title, source="MANUAL"))
    await _rescore(conn, tenant)
    await conn.commit()
    background_tasks.add_task(process_scoring_job_by_tenant, tenant)
    return Changed(seq=seq, status="CONFIRMED")


@router.post("/confirm", response_model=list[Changed])
async def confirm_many(batch: Batch, conn: Connection, user: Writer, background_tasks: BackgroundTasks) -> list[Changed]:
    """Confirm several suggestions at once: one check of the tenders, not one per fact."""
    tenant, afm = await _scope(conn, user)
    actor = await ensure_workspace_user(conn, user)
    done = []
    for seq in dict.fromkeys(batch.seqs):
        try:
            fact = await register.confirm(conn, tenant, afm, actor, seq, Confirmation())
        except FactError as exc:
            raise HTTPException(exc.status, f"#{seq}: {exc.message}") from exc
        await _audit(conn, tenant, actor, "company_fact.confirmed", _details(fact))
        done.append(Changed(seq=seq, status="CONFIRMED"))
    await _rescore(conn, tenant)
    await conn.commit()
    background_tasks.add_task(process_scoring_job_by_tenant, tenant)
    return done


@router.post("/{seq}/confirm", response_model=Changed)
async def confirm(
    seq: int, conn: Connection, user: Writer, background_tasks: BackgroundTasks,
    extra: Annotated[Confirmation | None, Body()] = None,
) -> Changed:
    tenant, afm = await _scope(conn, user)
    actor = await ensure_workspace_user(conn, user)
    try:
        fact = await register.confirm(conn, tenant, afm, actor, seq, extra or Confirmation())
    except FactError as exc:
        raise HTTPException(exc.status, exc.message) from exc
    await _audit(conn, tenant, actor, "company_fact.confirmed",
                 _details(fact, **(extra.model_dump(exclude_none=True) if extra else {})))
    await _rescore(conn, tenant)
    await conn.commit()
    background_tasks.add_task(process_scoring_job_by_tenant, tenant)
    return Changed(seq=seq, status="CONFIRMED")


@router.post("/{seq}/retire", response_model=Changed)
async def retire(seq: int, conn: Connection, user: Writer, background_tasks: BackgroundTasks) -> Changed:
    """Withdraw a confirmed fact or dismiss a suggestion. Only a confirmed fact
    counted, so only withdrawing one checks the tenders again."""
    tenant, afm = await _scope(conn, user)
    actor = await ensure_workspace_user(conn, user)
    try:
        fact = await register.retire(conn, tenant, afm, actor, seq)
    except FactError as exc:
        raise HTTPException(exc.status, exc.message) from exc
    await _audit(conn, tenant, actor, "company_fact.retired", _details(fact, was=fact["status"]))
    if fact["status"] == "CONFIRMED":
        await _rescore(conn, tenant)
    await conn.commit()
    if fact["status"] == "CONFIRMED":
        background_tasks.add_task(process_scoring_job_by_tenant, tenant)
    return Changed(seq=seq, status="RETIRED")


@router.get("/matches", response_model=list[Match])
async def list_matches(conn: Connection, user: Reader) -> list[Match]:
    """The owner's answers in force: which facts cover which experience and staff terms."""
    tenant, afm = await _scope(conn, user)
    return [Match(**row) for row in await fact_matches.list_matches(conn, tenant, afm)]


@router.post("/matches", status_code=201, response_model=Changed)
async def confirm_match(new: NewMatch, conn: Connection, user: Writer, background_tasks: BackgroundTasks) -> Changed:
    """These facts cover this term. The answer counts in every tender with the same term."""
    tenant, afm = await _scope(conn, user)
    actor = await ensure_workspace_user(conn, user)
    try:
        match = await fact_matches.confirm_match(conn, tenant, afm, actor, new)
    except FactError as exc:
        raise HTTPException(exc.status, exc.message) from exc
    await _audit(conn, tenant, actor, "fact_match.confirmed",
                 dict(match, process_id=str(new.process_id), term=new.term), object_type="fact_match")
    await _rescore(conn, tenant)
    await conn.commit()
    background_tasks.add_task(process_scoring_job_by_tenant, tenant)
    return Changed(seq=match["seq"], status="CONFIRMED")


@router.post("/matches/{seq}/retire", response_model=Changed)
async def retire_match(seq: int, conn: Connection, user: Writer, background_tasks: BackgroundTasks) -> Changed:
    tenant, afm = await _scope(conn, user)
    actor = await ensure_workspace_user(conn, user)
    try:
        match = await fact_matches.retire_match(conn, tenant, afm, actor, seq)
    except FactError as exc:
        raise HTTPException(exc.status, exc.message) from exc
    await _audit(conn, tenant, actor, "fact_match.retired", match, object_type="fact_match")
    await _rescore(conn, tenant)
    await conn.commit()
    background_tasks.add_task(process_scoring_job_by_tenant, tenant)
    return Changed(seq=seq, status="RETIRED")
