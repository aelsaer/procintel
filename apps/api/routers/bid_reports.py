"""Committee-ready, evidence-backed BID/NO-BID reports."""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.auth.jwt_verifier import AuthenticatedUser
from services.intelligence.tender_brief import links_for_display_identifier
from services.product.bid_report import recommended_actions, render_bid_report_pdf
from services.product.entitlements import EntitlementLimitExceeded, consume_entitlement
from services.product import tender_marks
from services.product.notices import scope_info
from services.product.tender_decision import decide_tender, load_requirements, load_tender
from services.product.verdict import Verdict

from ..auth import get_current_user
from ..db import get_tenant_scoped_conn
from ..workspace import tenant_uuid

router = APIRouter(prefix="/v1/bid-reports", tags=["bids"])


class VerdictAnswer(BaseModel):
    key: str
    question: str
    answer: str
    tone: str


class MarkState(BaseModel):
    """What the owner said about the tender (services/product/tender_marks.py)."""

    invitation: str | None = None
    invitation_at: datetime | None = None
    # False: the answer was given before the notice last changed, so it no longer counts.
    invitation_current: bool = False
    override: str | None = None
    override_rule: str | None = None
    override_at: datetime | None = None


class VerdictResponse(BaseModel):
    """Bid decision or lead action with the sentence that explains it."""

    process_id: str
    verdict: str
    headline: str
    decided_by: str
    certainty: str
    answers: list[VerdictAnswer]
    partner_for: list[str] = Field(default_factory=list)
    # A direct award: whether the buyer asked the company, and the answer in effect.
    asks_invitation: bool = False
    invitation: str | None = None
    # The rule the owner may set aside with a reason.
    overridable: str | None = None
    marks: MarkState | None = None


class BidReportResponse(BaseModel):
    process_id: str
    public_id: str
    title: str
    generated_at: datetime
    lot: str="ALL"
    verdict: VerdictResponse
    # The older three-way value (BID, CONDITIONAL, NO_BID), derived from the verdict.
    recommendation: str
    recommendation_reasons: list[str]
    opportunity_score: float
    data_confidence: float
    buyer_name: str | None = None
    budget: Decimal | None = None
    budget_net: Decimal | None = None
    currency: str = "EUR"
    deadline: datetime | None = None
    geography: list[str] = Field(default_factory=list)
    fit: dict[str, float] = Field(default_factory=dict)
    risks: list[dict[str, Any]] = Field(default_factory=list)
    mandatory_requirements: list[dict[str, Any]] = Field(default_factory=list)
    missing_certificates: list[dict[str, Any]] = Field(default_factory=list)
    competitors: list[dict[str, Any]] = Field(default_factory=list)
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    next_actions: list[dict[str, str]] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    winnability: str | None = None
    bid_signals: dict[str, Any] | None = None


def verdict_response(process_id: uuid.UUID, verdict: Verdict, marks: dict[str, Any] | None = None) -> VerdictResponse:
    return VerdictResponse(
        process_id=str(process_id), **verdict.as_dict(), marks=MarkState(**marks) if marks is not None else None,
    )


async def owner_marks(conn: AsyncConnection, *, process_id: uuid.UUID, tenant_id: uuid.UUID,
                      lot: str = "ALL") -> dict[str, Any] | None:
    key = dict(tenant=tenant_id, process=process_id, lot=lot)
    key["afm"] = (await conn.execute(
        sa.text("SELECT company_afm FROM business_profiles WHERE tenant_id=:tenant"), key,
    )).scalar()
    if not key["afm"]:
        return None
    return await tender_marks.state(conn, key, (await scope_info(conn, key))["version"])


async def _load_core(conn: AsyncConnection, *, process_id: uuid.UUID, tenant_id: uuid.UUID) -> Any:
    core = await load_tender(conn, process_id=process_id, tenant_id=tenant_id)
    if core is None:
        raise HTTPException(status_code=404, detail="procurement process not found")
    return core


async def _build_report(
    conn: AsyncConnection,
    *,
    process_id: uuid.UUID,
    tenant_id: uuid.UUID, lot: str='ALL',
) -> BidReportResponse:
    core = await _load_core(conn, process_id=process_id, tenant_id=tenant_id)
    requirements = await load_requirements(conn, process_id=process_id, tenant_id=tenant_id,lot=lot)
    missing_requirements = [
        requirement
        for requirement in requirements
        if requirement["mandatory"]
        and requirement["status"] in {"MISSING", "PARTIAL", "UNREVIEWED"}
    ]
    missing_certificates = [
        requirement
        for requirement in requirements
        if requirement["requirement_type"] == "CERTIFICATE"
        and requirement["status"] != "MET"
        and not requirement["has_certificate"]
    ]

    participant_rows = (
        await conn.execute(
            sa.text(
                """
                SELECT
                    COALESCE(entity.canonical_name, participation.participant_name_raw,
                             participation.participant_afm_raw) AS name,
                    participation.participation_role AS role,
                    participation.evidence_type,
                    participation.confidence,
                    participation.source_page,
                    participation.document_id
                FROM process_participations participation
                LEFT JOIN entities entity ON entity.id = participation.entity_id
                WHERE participation.process_id = CAST(:process_id AS UUID)
                ORDER BY
                    (participation.participation_role = 'WINNER') DESC,
                    participation.confidence DESC,
                    name
                """
            ),
            {"process_id": str(process_id)},
        )
    ).mappings().all()
    competitors = [
        {
            **dict(row),
            "confidence": float(row["confidence"]),
            "label": (
                f"{row['name']} · "
                f"{'πιθανός incumbent' if row['role'] == 'WINNER' else 'τεκμηριωμένος συμμετέχων'}"
            ),
        }
        for row in participant_rows
    ]

    evidence_rows = (
        await conn.execute(
            sa.text(
                """
                SELECT DISTINCT ON (document.id)
                    document.id AS document_id,
                    COALESCE(document.title, document.document_type, 'Official document') AS title,
                    document.source_url,
                    source.source_system,
                    source.source_native_id,
                    identifier.scheme AS identifier_scheme,
                    identifier.value_normalized AS source_identifier
                FROM procurement_acts act
                JOIN source_records source ON source.id = act.source_record_id
                LEFT JOIN document_act_links document_link ON document_link.act_id = act.id
                LEFT JOIN documents document ON document.id = document_link.document_id
                LEFT JOIN act_identifiers identifier
                  ON identifier.act_id = act.id
                 AND identifier.scheme IN ('ADAM', 'ADA', 'TED_NOTICE_ID')
                WHERE act.process_id = CAST(:process_id AS UUID)
                  AND (
                      document.id IS NOT NULL
                      OR identifier.value_normalized IS NOT NULL
                  )
                ORDER BY
                    document.id,
                    (identifier.scheme = 'ADAM') DESC,
                    source.fetched_at DESC
                LIMIT 30
                """
            ),
            {"process_id": str(process_id)},
        )
    ).mappings().all()
    evidence: list[dict[str, Any]] = []
    for row in evidence_rows:
        official_url, inferred_document_url = links_for_display_identifier(
            row["identifier_scheme"],
            row["source_identifier"],
        )
        url = row["source_url"] or inferred_document_url or official_url
        evidence.append(
            {
                "document_id": str(row["document_id"]) if row["document_id"] else None,
                "title": row["title"],
                "label": row["source_identifier"] or row["title"],
                "source_system": row["source_system"],
                "source_identifier": row["source_identifier"],
                "url": url,
            }
        )

    location_rows = (
        await conn.execute(
            sa.text(
                """
                SELECT DISTINCT COALESCE(
                    location.municipality_name,
                    location.regional_unit_name,
                    location.region_name,
                    location.place_text,
                    location.nuts_code
                ) AS label
                FROM procurement_acts act
                JOIN act_locations location ON location.act_id = act.id
                WHERE act.process_id = CAST(:process_id AS UUID)
                LIMIT 12
                """
            ),
            {"process_id": str(process_id)},
        )
    ).scalars().all()

    deadline = core["deadline"]
    verdict, signals = await decide_tender(
        conn, tender=core, requirements=requirements, process_id=process_id, tenant_id=tenant_id,lot=lot,
    )
    fit = {
        "cpv": float(core["cpv_fit"]),
        "buyer": float(core["buyer_fit"]),
        "timing": float(core["timing_fit"]),
        "competition": float(core["competition_fit"]),
        "value": float(core["value_fit"]),
    }
    risks: list[dict[str, Any]] = []
    risks.extend(
        {
            "code": "MANDATORY_REQUIREMENT",
            "severity": "ERROR" if requirement["status"] == "MISSING" else "WARNING",
            "label": requirement["title"],
            "evidence_document_id": (
                str(requirement["evidence_document_id"])
                if requirement["evidence_document_id"]
                else None
            ),
            "evidence_page": requirement["evidence_page"],
        }
        for requirement in missing_requirements
    )
    if signals is not None:
        risks.extend(
            {"code": "SHORT_SUBMISSION_WINDOW", "severity": "WARNING", "label": signal.explanation}
            for signal in signals.signals
            if signal.code == "T-01" and signal.value.get("unusually_short")
        )
    if not evidence:
        risks.append(
            {
                "code": "NO_OFFICIAL_EVIDENCE",
                "severity": "ERROR",
                "label": "Δεν υπάρχουν διαθέσιμα επίσημα έγγραφα ή identifiers.",
            }
        )

    serial_requirements = [
        {
            **requirement,
            "id": str(requirement["id"]),
            "evidence_document_id": (
                str(requirement["evidence_document_id"])
                if requirement["evidence_document_id"]
                else None
            ),
        }
        for requirement in requirements
        if requirement["mandatory"]
    ]
    serial_missing_certificates = [
        {
            **requirement,
            "id": str(requirement["id"]),
            "evidence_document_id": (
                str(requirement["evidence_document_id"])
                if requirement["evidence_document_id"]
                else None
            ),
        }
        for requirement in missing_certificates
    ]
    next_actions = recommended_actions(
        verdict=verdict.verdict,
        partner_for=verdict.partner_for,
        missing_requirements=missing_requirements,
        missing_certificates=missing_certificates,
        deadline=deadline,
    )
    limitations = [
        "Η σύσταση είναι συμβουλευτική και δεν αποτελεί πρόβλεψη νίκης.",
        "Οι απαιτήσεις πρέπει να επιβεβαιώνονται στο ισχύον επίσημο τεύχος.",
    ]
    if float(core["data_confidence"]) < 70:
        limitations.append("Η χαμηλή κάλυψη δεδομένων μειώνει τη βεβαιότητα της σύστασης.")

    return BidReportResponse(
        process_id=str(process_id),
        public_id=core["public_id"],
        title=(core["title"] or core["public_id"])+(f" · Τμήμα {lot}" if lot!="ALL" else ""),
        generated_at=datetime.now(timezone.utc),
        lot=lot,verdict=verdict_response(process_id, verdict),
        recommendation=verdict.recommendation,
        recommendation_reasons=[verdict.headline],
        opportunity_score=float(core["opportunity_score"]),
        data_confidence=float(core["data_confidence"]),
        buyer_name=core["buyer_name"],
        budget=core["budget"],
        budget_net=core["budget_net"],
        currency=core["currency"] or "EUR",
        deadline=deadline,
        geography=[label for label in location_rows if label],
        fit=fit,
        risks=risks,
        mandatory_requirements=serial_requirements,
        missing_certificates=serial_missing_certificates,
        competitors=competitors,
        evidence=evidence,
        next_actions=next_actions,
        limitations=limitations,
        winnability=signals.winnability if signals is not None else None,
        bid_signals=signals.as_dict() if signals is not None else None,
    )


@router.get("/{process_id}", response_model=BidReportResponse)
async def get_bid_report(
    process_id: uuid.UUID,
    conn: AsyncConnection = Depends(get_tenant_scoped_conn),
    user: AuthenticatedUser = Depends(get_current_user), lot: str='ALL',
) -> BidReportResponse:
    try:
        await consume_entitlement(
            conn,
            tenant_id=tenant_uuid(user),
            metric_code="ai_reports_month",
        )
    except EntitlementLimitExceeded as exc:
        raise HTTPException(
            status_code=402,
            detail={
                "code": "ENTITLEMENT_LIMIT",
                "metric": exc.metric_code,
                "limit": exc.limit,
                "usage": exc.usage,
            },
        ) from exc
    return await _build_report(
        conn,
        process_id=process_id,
        tenant_id=tenant_uuid(user),lot=lot,
    )


@router.get("/{process_id}/verdict", response_model=VerdictResponse)
async def get_verdict(
    process_id: uuid.UUID,
    conn: AsyncConnection = Depends(get_tenant_scoped_conn),
    user: AuthenticatedUser = Depends(get_current_user), lot: str='ALL',
) -> VerdictResponse:
    """The bid-or-skip answer alone, for the tender page. Not a metered report."""
    tenant_id = tenant_uuid(user)
    core = await _load_core(conn, process_id=process_id, tenant_id=tenant_id)
    requirements = await load_requirements(conn, process_id=process_id, tenant_id=tenant_id,lot=lot)
    verdict, _ = await decide_tender(
        conn, tender=core, requirements=requirements, process_id=process_id, tenant_id=tenant_id,lot=lot,
    )
    marks = await owner_marks(conn, process_id=process_id, tenant_id=tenant_id, lot=lot)
    return verdict_response(process_id, verdict, marks)


@router.get("/{process_id}/pdf")
async def download_bid_report(
    process_id: uuid.UUID,
    conn: AsyncConnection = Depends(get_tenant_scoped_conn),
    user: AuthenticatedUser = Depends(get_current_user), lot: str='ALL',
) -> Response:
    report = await _build_report(
        conn,
        process_id=process_id,
        tenant_id=tenant_uuid(user),lot=lot,
    )
    pdf = render_bid_report_pdf(report.model_dump(mode="json"))
    safe_public_id = re.sub(r"[^A-Za-z0-9_-]+", "-", report.public_id).strip("-")
    filename = f"procintel-bid-report-{safe_public_id or process_id}.pdf"
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
