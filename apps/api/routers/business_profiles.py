"""Tenant-persisted business profile and explainable classification."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.auth.jwt_verifier import AuthenticatedUser
from packages.domain.tables import (
    business_profile_terms,
    business_profiles,
    opportunity_relevance_feedback,
    opportunity_score_jobs,
    procurement_processes,
)
from services.analytics.profile_classification import CpvCatalogEntry, ClassifiedTerm, classify_business_description
from services.analytics.scoring_worker import process_scoring_job_by_tenant
from services.ingestion.connectors.khmdhs.afm import valid_greek_afm
from services.product.bid_cost import ASSUMED_MARGIN_PCT, DEFAULT_DAY_RATE, margin_from_accounts

from ..auth import get_current_user, require_role
from ..db import get_tenant_scoped_conn
from ..workspace import ensure_workspace_user, tenant_uuid

router = APIRouter(prefix="/v1/business-profile", tags=["workspace"])
_WRITE_ROLES = ("OWNER", "ADMIN", "ANALYST", "SALES", "BID_MANAGER")
_cpv_catalog_cache: tuple[CpvCatalogEntry, ...] = ()
_cpv_catalog_count = -1
class ProfileTermResponse(BaseModel):
    id: str | None = None
    term_type: str
    value: str
    label: str
    confidence: float
    reason: str
    source: str = "RULE"
    is_active: bool = True


class CompanyRecord(BaseModel):
    id: str
    name: str


class BusinessProfileResponse(BaseModel):
    id: str
    company_name: str | None = None
    company_afm: str | None = None
    # The company's records in the procurement data that carry this ΑΦΜ.
    company_records: list[CompanyRecord] = Field(default_factory=list)
    description: str
    cpv_prefixes: list[str]
    keywords: list[str]
    excluded_cpv_prefixes: list[str]
    excluded_keywords: list[str]
    nuts_codes: list[str]
    municipality: str | None = None
    buyer_types: list[str]
    procedure_types: list[str]
    amount_min: Decimal | None = None
    amount_max: Decimal | None = None
    bid_cost: Decimal | None = None
    margin_pct: Decimal | None = None
    bid_day_rate: Decimal | None = None
    # Used for each tender when the fields above are empty (services/product/bid_cost.py).
    default_day_rate: float = DEFAULT_DAY_RATE
    estimated_margin_pct: float = ASSUMED_MARGIN_PCT
    estimated_margin_year: int | None = None  # None: assumed, the company's accounts were not read
    classification_version: int
    classified_at: datetime | None = None
    updated_at: datetime
    terms: list[ProfileTermResponse]


class BusinessProfileUpdate(BaseModel):
    company_name: str | None = Field(default=None, max_length=250)
    description: str = Field(default="", max_length=10_000)
    cpv_prefixes: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    excluded_cpv_prefixes: list[str] = Field(default_factory=list)
    excluded_keywords: list[str] = Field(default_factory=list)
    nuts_codes: list[str] = Field(default_factory=list)
    municipality: str | None = Field(default=None, max_length=160)
    buyer_types: list[str] = Field(default_factory=list)
    procedure_types: list[str] = Field(default_factory=list)
    amount_min: Decimal | None = Field(default=None, ge=0)
    amount_max: Decimal | None = Field(default=None, ge=0)
    # What one offer costs to prepare and the share of a contract the company
    # keeps. Left out, the saved values stay; null clears them.
    bid_cost: Decimal | None = Field(default=None, ge=0, le=10_000_000)
    margin_pct: Decimal | None = Field(default=None, ge=0, le=100)
    # What a working day on an offer costs, for the per-tender estimate.
    bid_day_rate: Decimal | None = Field(default=None, ge=0, le=100_000)
    # The company's own ΑΦΜ, so the verdict knows its contracts. Left out, the
    # saved value stays; null clears it.
    company_afm: str | None = Field(default=None, max_length=20)
    classify: bool = True


class OpportunityScoringStatusResponse(BaseModel):
    status: str
    reason: str | None = None
    requested_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: dict[str, Any] | None = None


class ClassificationRequest(BaseModel):
    description: str = Field(min_length=3, max_length=10_000)


class RelevanceFeedbackRequest(BaseModel):
    process_id: uuid.UUID
    label: str
    reason: str | None = Field(default=None, max_length=1000)


class RelevanceFeedbackResponse(BaseModel):
    id: str
    process_id: str
    label: str
    reason: str | None = None
    updated_at: datetime


def _term_response(term: ClassifiedTerm) -> ProfileTermResponse:
    return ProfileTermResponse(
        term_type=term.term_type,
        value=term.value,
        label=term.label,
        confidence=term.confidence,
        reason=term.reason,
        source=term.source,
    )


async def _load_cpv_catalog(conn: AsyncConnection) -> tuple[CpvCatalogEntry, ...]:
    global _cpv_catalog_cache, _cpv_catalog_count
    count = int((await conn.execute(sa.text("SELECT COUNT(*) FROM cpv_codes"))).scalar_one())
    if count == _cpv_catalog_count:
        return _cpv_catalog_cache
    rows = (
        await conn.execute(
            sa.text(
                """
                SELECT code, description_el, description_en, parent_code
                FROM cpv_codes
                ORDER BY code
                """
            )
        )
    ).all()
    _cpv_catalog_cache = tuple(
        CpvCatalogEntry(
            code=row.code,
            description_el=row.description_el,
            description_en=row.description_en,
            parent_code=row.parent_code,
        )
        for row in rows
    )
    _cpv_catalog_count = count
    return _cpv_catalog_cache


async def _classify(conn: AsyncConnection, description: str) -> list[ClassifiedTerm]:
    return classify_business_description(description, await _load_cpv_catalog(conn))


_COMPANY_RECORDS = sa.text(
    """
    SELECT DISTINCT entity.id, entity.canonical_name
    FROM entity_identifiers identifier JOIN entities entity ON entity.id = identifier.entity_id
    WHERE identifier.scheme = 'AFM' AND identifier.value_normalized = :afm AND identifier.is_current
    ORDER BY entity.canonical_name
    """
)


def company_afm(value: str | None) -> str | None:
    """Nine digits with a valid check digit, or None for an empty value."""
    digits = "".join(char for char in value or "" if char.isdigit())
    if not (value or "").strip():
        return None
    if len(digits) != 9 or not valid_greek_afm(digits):
        raise HTTPException(status_code=422, detail="company_afm is not a valid Greek ΑΦΜ")
    return digits


async def _serialize(conn: AsyncConnection, profile_id: uuid.UUID) -> BusinessProfileResponse:
    row = (await conn.execute(sa.select(business_profiles).where(business_profiles.c.id == profile_id))).one()
    term_rows = (
        await conn.execute(
            sa.select(business_profile_terms)
            .where(business_profile_terms.c.profile_id == profile_id)
            .order_by(business_profile_terms.c.confidence.desc(), business_profile_terms.c.label)
        )
    ).all()
    records = []
    margin = margin_from_accounts([])
    if row.company_afm:
        records = [
            CompanyRecord(id=str(record.id), name=" ".join(str(record.canonical_name).replace(",", " ").split()))
            for record in (await conn.execute(_COMPANY_RECORDS, {"afm": row.company_afm})).all()
        ]
        if records:
            margin = margin_from_accounts((await conn.execute(sa.text(
                "SELECT fiscal_year, turnover, other_income, profit_before_tax FROM company_financials "
                "WHERE entity_id = ANY(CAST(:ids AS uuid[]))"
            ), {"ids": [record.id for record in records]})).mappings().all())
    return BusinessProfileResponse(
        id=str(row.id),
        company_name=row.company_name,
        company_afm=row.company_afm,
        company_records=records,
        description=row.description,
        cpv_prefixes=row.cpv_prefixes or [],
        keywords=row.keywords or [],
        excluded_cpv_prefixes=row.excluded_cpv_prefixes or [],
        excluded_keywords=row.excluded_keywords or [],
        nuts_codes=row.nuts_codes or [],
        municipality=row.municipality,
        buyer_types=row.buyer_types or [],
        procedure_types=row.procedure_types or [],
        amount_min=row.amount_min,
        amount_max=row.amount_max,
        bid_cost=row.bid_cost,
        margin_pct=row.margin_pct,
        bid_day_rate=row.bid_day_rate,
        estimated_margin_pct=round(margin.pct, 1),
        estimated_margin_year=margin.fiscal_year,
        classification_version=row.classification_version,
        classified_at=row.classified_at,
        updated_at=row.updated_at,
        terms=[
            ProfileTermResponse(
                id=str(term.id), term_type=term.term_type, value=term.value, label=term.label,
                confidence=float(term.confidence), reason=term.reason, source=term.source,
                is_active=term.is_active,
            )
            for term in term_rows
        ],
    )


@router.post("/classify", response_model=list[ProfileTermResponse])
async def classify_profile(
    body: ClassificationRequest,
    conn: AsyncConnection = Depends(get_tenant_scoped_conn),
    _: AuthenticatedUser = Depends(get_current_user),
) -> list[ProfileTermResponse]:
    return [_term_response(term) for term in await _classify(conn, body.description)]


@router.get("", response_model=BusinessProfileResponse)
async def get_business_profile(
    conn: AsyncConnection = Depends(get_tenant_scoped_conn),
    user: AuthenticatedUser = Depends(get_current_user),
) -> BusinessProfileResponse:
    tenant_id = tenant_uuid(user)
    profile_id = (await conn.execute(sa.select(business_profiles.c.id).where(business_profiles.c.tenant_id == tenant_id))).scalar_one_or_none()
    if profile_id is None:
        user_id = await ensure_workspace_user(conn, user)
        profile_id = uuid.uuid4()
        await conn.execute(
            business_profiles.insert().values(id=profile_id, tenant_id=tenant_id, created_by=user_id)
        )
    return await _serialize(conn, profile_id)


@router.get("/scoring-status", response_model=OpportunityScoringStatusResponse)
async def get_opportunity_scoring_status(
    conn: AsyncConnection = Depends(get_tenant_scoped_conn),
    user: AuthenticatedUser = Depends(get_current_user),
) -> OpportunityScoringStatusResponse:
    row = (
        await conn.execute(
            sa.select(opportunity_score_jobs).where(
                opportunity_score_jobs.c.tenant_id == tenant_uuid(user)
            )
        )
    ).first()
    if row is None:
        return OpportunityScoringStatusResponse(status="IDLE")
    return OpportunityScoringStatusResponse(
        status=row.status,
        reason=row.reason,
        requested_at=row.requested_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
        error=row.error,
    )


@router.get("/relevance-feedback", response_model=list[RelevanceFeedbackResponse])
async def list_relevance_feedback(
    conn: AsyncConnection = Depends(get_tenant_scoped_conn),
    user: AuthenticatedUser = Depends(get_current_user),
) -> list[RelevanceFeedbackResponse]:
    rows = (
        await conn.execute(
            sa.select(opportunity_relevance_feedback)
            .select_from(
                opportunity_relevance_feedback.join(
                    business_profiles,
                    business_profiles.c.tenant_id
                    == opportunity_relevance_feedback.c.tenant_id,
                )
            )
            .where(
                opportunity_relevance_feedback.c.tenant_id == tenant_uuid(user),
                opportunity_relevance_feedback.c.profile_version
                == business_profiles.c.classification_version,
            )
            .order_by(opportunity_relevance_feedback.c.updated_at.desc())
        )
    ).all()
    return [
        RelevanceFeedbackResponse(
            id=str(row.id),
            process_id=str(row.process_id),
            label=row.label,
            reason=row.reason,
            updated_at=row.updated_at,
        )
        for row in rows
    ]


@router.put("/relevance-feedback", response_model=RelevanceFeedbackResponse)
async def set_relevance_feedback(
    body: RelevanceFeedbackRequest,
    background_tasks: BackgroundTasks,
    conn: AsyncConnection = Depends(get_tenant_scoped_conn),
    user: AuthenticatedUser = Depends(require_role(*_WRITE_ROLES)),
) -> RelevanceFeedbackResponse:
    label = body.label.strip().upper()
    if label not in {"RELEVANT", "IRRELEVANT"}:
        raise HTTPException(status_code=422, detail="label must be RELEVANT or IRRELEVANT")
    exists = (
        await conn.execute(
            sa.select(procurement_processes.c.id).where(procurement_processes.c.id == body.process_id)
        )
    ).scalar_one_or_none()
    if exists is None:
        raise HTTPException(status_code=404, detail="procurement process not found")

    tenant_id = tenant_uuid(user)
    user_id = await ensure_workspace_user(conn, user)
    profile_version = (
        await conn.execute(
            sa.select(business_profiles.c.classification_version).where(
                business_profiles.c.tenant_id == tenant_id
            )
        )
    ).scalar_one_or_none() or 1
    now = datetime.now(timezone.utc)
    feedback_id = uuid.uuid4()
    row = (
        await conn.execute(
            pg_insert(opportunity_relevance_feedback)
            .values(
                id=feedback_id,
                tenant_id=tenant_id,
                user_id=user_id,
                process_id=body.process_id,
                profile_version=profile_version,
                label=label,
                reason=body.reason,
                updated_at=now,
            )
            .on_conflict_do_update(
                index_elements=[
                    opportunity_relevance_feedback.c.tenant_id,
                    opportunity_relevance_feedback.c.process_id,
                ],
                set_={
                    "user_id": user_id,
                    "profile_version": profile_version,
                    "label": label,
                    "reason": body.reason,
                    "updated_at": now,
                },
            )
            .returning(opportunity_relevance_feedback)
        )
    ).one()
    await conn.execute(
        pg_insert(opportunity_score_jobs)
        .values(
            tenant_id=tenant_id,
            status="QUEUED",
            reason="RELEVANCE_FEEDBACK_CHANGED",
            requested_at=now,
        )
        .on_conflict_do_update(
            index_elements=[opportunity_score_jobs.c.tenant_id],
            set_={
                "status": "QUEUED",
                "reason": "RELEVANCE_FEEDBACK_CHANGED",
                "requested_at": now,
                "error": None,
            },
        )
    )
    await conn.commit()
    background_tasks.add_task(process_scoring_job_by_tenant, tenant_id)
    return RelevanceFeedbackResponse(
        id=str(row.id),
        process_id=str(row.process_id),
        label=row.label,
        reason=row.reason,
        updated_at=row.updated_at,
    )


@router.delete("/relevance-feedback/{process_id}", status_code=204)
async def delete_relevance_feedback(
    process_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    conn: AsyncConnection = Depends(get_tenant_scoped_conn),
    user: AuthenticatedUser = Depends(require_role(*_WRITE_ROLES)),
) -> None:
    tenant_id = tenant_uuid(user)
    await conn.execute(
        opportunity_relevance_feedback.delete().where(
            opportunity_relevance_feedback.c.tenant_id == tenant_id,
            opportunity_relevance_feedback.c.process_id == process_id,
        )
    )
    await conn.execute(
        pg_insert(opportunity_score_jobs)
        .values(
            tenant_id=tenant_id,
            status="QUEUED",
            reason="RELEVANCE_FEEDBACK_REMOVED",
            requested_at=sa.func.now(),
        )
        .on_conflict_do_update(
            index_elements=[opportunity_score_jobs.c.tenant_id],
            set_={
                "status": "QUEUED",
                "reason": "RELEVANCE_FEEDBACK_REMOVED",
                "requested_at": sa.func.now(),
                "error": None,
            },
        )
    )
    await conn.commit()
    background_tasks.add_task(process_scoring_job_by_tenant, tenant_id)


@router.put("", response_model=BusinessProfileResponse)
async def update_business_profile(
    body: BusinessProfileUpdate,
    background_tasks: BackgroundTasks,
    conn: AsyncConnection = Depends(get_tenant_scoped_conn),
    user: AuthenticatedUser = Depends(require_role(*_WRITE_ROLES)),
) -> BusinessProfileResponse:
    if body.amount_min is not None and body.amount_max is not None and body.amount_min > body.amount_max:
        raise HTTPException(status_code=422, detail="amount_min must not exceed amount_max")

    tenant_id = tenant_uuid(user)
    user_id = await ensure_workspace_user(conn, user)
    now = datetime.now(timezone.utc)
    classified = await _classify(conn, body.description) if body.classify else []
    inferred_cpv = [
        term.value for term in classified
        if term.term_type == "CPV_PREFIX" and term.confidence >= 0.8
    ]
    inferred_keywords = [term.value for term in classified if term.term_type == "KEYWORD"]
    cpv_prefixes = list(dict.fromkeys(body.cpv_prefixes or inferred_cpv))
    keywords = list(dict.fromkeys(body.keywords or inferred_keywords))
    profile_id = uuid.uuid4()
    # Fields a client may leave out to keep what is saved.
    kept = {key: getattr(body, key) for key in ("bid_cost", "margin_pct", "bid_day_rate")
            if key in body.model_fields_set}
    if "company_afm" in body.model_fields_set:
        kept["company_afm"] = company_afm(body.company_afm)

    await conn.execute(
        pg_insert(business_profiles)
        .values(
            id=profile_id, tenant_id=tenant_id, created_by=user_id,
            company_name=body.company_name, description=body.description,
            cpv_prefixes=cpv_prefixes, keywords=keywords, nuts_codes=body.nuts_codes,
            excluded_cpv_prefixes=body.excluded_cpv_prefixes,
            excluded_keywords=body.excluded_keywords,
            municipality=body.municipality, buyer_types=body.buyer_types,
            procedure_types=body.procedure_types, amount_min=body.amount_min,
            amount_max=body.amount_max, classified_at=now, updated_at=now, **kept,
        )
        .on_conflict_do_update(
            index_elements=[business_profiles.c.tenant_id],
            set_={
                "company_name": body.company_name, "description": body.description,
                "cpv_prefixes": cpv_prefixes, "keywords": keywords, "nuts_codes": body.nuts_codes,
                "excluded_cpv_prefixes": body.excluded_cpv_prefixes,
                "excluded_keywords": body.excluded_keywords,
                "municipality": body.municipality, "buyer_types": body.buyer_types,
                "procedure_types": body.procedure_types, "amount_min": body.amount_min,
                "amount_max": body.amount_max, "classified_at": now, "updated_at": now, **kept,
                "classification_version": business_profiles.c.classification_version + 1,
            },
        )
    )
    actual_profile_id = (await conn.execute(sa.select(business_profiles.c.id).where(business_profiles.c.tenant_id == tenant_id))).scalar_one()
    if body.classify:
        await conn.execute(business_profile_terms.delete().where(business_profile_terms.c.profile_id == actual_profile_id))
        for term in classified:
            await conn.execute(
                business_profile_terms.insert().values(
                    id=uuid.uuid4(), profile_id=actual_profile_id, term_type=term.term_type,
                    value=term.value, label=term.label, confidence=term.confidence,
                    reason=term.reason, source=term.source,
                    is_active=(
                        term.value in cpv_prefixes
                        if term.term_type == "CPV_PREFIX"
                        else term.value in keywords
                    ),
                )
            )
    await conn.execute(
        pg_insert(opportunity_score_jobs)
        .values(tenant_id=tenant_id, status="QUEUED", reason="BUSINESS_PROFILE_CHANGED", requested_at=now)
        .on_conflict_do_update(
            index_elements=[opportunity_score_jobs.c.tenant_id],
            set_={"status": "QUEUED", "reason": "BUSINESS_PROFILE_CHANGED", "requested_at": now, "error": None},
        )
    )
    response = await _serialize(conn, actual_profile_id)
    await conn.commit()
    background_tasks.add_task(process_scoring_job_by_tenant, tenant_id)
    return response
