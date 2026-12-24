"""GET /v1/companies/{id}, GET /v1/companies/{id}/contracts —
description.txt §5.3, §30.1. `legal_form`/`company_status` stay None until
the ΓΕΜΗ connector populates `entity_company_snapshots` — that's a data-gap,
not a bug, and is left explicit rather than guessed.
"""

from __future__ import annotations

import os

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.auth.jwt_verifier import AuthenticatedUser
from packages.domain.tables import (
    act_parties,
    entities,
    entity_company_snapshots,
    procurement_acts,
)
from packages.schemas.responses import CompanyContractsResponse, CompanySummaryResponse
from packages.source_clients.retry import (
    CircuitOpenError,
    RateLimitedError,
    TransientServerError,
)
from packages.source_clients.raw_store import LocalFilesystemRawStore
from services.analytics.head_to_head import company_head_to_head
from services.analytics.records import company_record
from services.analytics.web_presence import company_web_intel
from services.ingestion.connectors.gemi.client import (
    GemiAuthenticationError,
    GemiClient,
    GemiInvalidResponseError,
)
from services.ingestion.connectors.gemi.config import GemiConnectorConfig
from services.ingestion.connectors.gemi.provider import (
    CompanySearchQuery,
    GemiCompanyRegistryProvider,
)
from services.ingestion.connectors.gemi.resolve import resolve_company_by_gemi

from ..auth import get_current_user, require_role
from ..db import get_conn
from ..queries import load_entity_vat, parse_uuid_or_422
from .contracts import build_contract_response

router = APIRouter(prefix="/v1/companies", tags=["companies"])


def _registry_provider() -> tuple[GemiClient, GemiCompanyRegistryProvider]:
    try:
        client = GemiClient(GemiConnectorConfig.from_env())
    except RuntimeError as exc:
        raise HTTPException(
            status_code=503,
            detail="ΓΕΜΗ OpenData is not configured on this deployment",
        ) from exc
    return client, GemiCompanyRegistryProvider(client)


def _registry_http_exception(exc: Exception) -> HTTPException:
    if isinstance(exc, GemiAuthenticationError):
        return HTTPException(
            status_code=503,
            detail="Η αυθεντικοποίηση προς το ΓΕΜΗ απέτυχε",
        )
    if isinstance(exc, RateLimitedError):
        retry_after = max(1, int(exc.retry_after or 60))
        return HTTPException(
            status_code=503,
            detail="Το όριο αιτημάτων του ΓΕΜΗ εξαντλήθηκε προσωρινά",
            headers={"Retry-After": str(retry_after)},
        )
    if isinstance(exc, GemiInvalidResponseError):
        return HTTPException(
            status_code=502,
            detail="Το ΓΕΜΗ επέστρεψε μη έγκυρη JSON απάντηση",
        )
    if isinstance(exc, (TransientServerError, CircuitOpenError, httpx.TransportError)):
        return HTTPException(
            status_code=503,
            detail="Το ΓΕΜΗ δεν είναι προσωρινά διαθέσιμο",
        )
    return HTTPException(status_code=502, detail="Η κλήση προς το ΓΕΜΗ απέτυχε")


@router.get("/registry/search", response_model=list[dict])
async def search_gemi_registry(
    name: str | None = Query(default=None, max_length=300),
    kad: str | None = Query(default=None, max_length=30),
    status: str | None = Query(default=None, max_length=80),
    prefecture: str | None = Query(default=None, max_length=80),
    municipality: str | None = Query(default=None, max_length=80),
    _: AuthenticatedUser = Depends(get_current_user),
) -> list[dict]:
    if not any((name, kad, status, prefecture, municipality)):
        raise HTTPException(status_code=422, detail="at least one registry filter is required")
    client, provider = _registry_provider()
    try:
        companies = await provider.search(
            CompanySearchQuery(
                name=name,
                kad=kad,
                status=status,
                prefecture=prefecture,
                municipality=municipality,
            )
        )
        return [company.model_dump(mode="json") for company in companies]
    except (
        GemiAuthenticationError,
        RateLimitedError,
        GemiInvalidResponseError,
        TransientServerError,
        CircuitOpenError,
        httpx.TransportError,
    ) as exc:
        raise _registry_http_exception(exc) from exc
    finally:
        await client.aclose()


@router.post("/registry/resolve/{gemi_number}", response_model=dict)
async def resolve_gemi_registry_number(
    gemi_number: str,
    conn: AsyncConnection = Depends(get_conn),
    _: AuthenticatedUser = Depends(
        require_role("OWNER", "ADMIN", "ANALYST", "SALES", "BID_MANAGER")
    ),
) -> dict:
    client, provider = _registry_provider()
    try:
        result = await resolve_company_by_gemi(
            conn,
            provider=provider,
            raw_store=LocalFilesystemRawStore(
                os.environ.get("RAW_STORE_ROOT", "./raw")
            ),
            gemi_number=gemi_number,
        )
    except (
        GemiAuthenticationError,
        RateLimitedError,
        GemiInvalidResponseError,
        TransientServerError,
        CircuitOpenError,
        httpx.TransportError,
    ) as exc:
        raise _registry_http_exception(exc) from exc
    finally:
        await client.aclose()
    if result is None:
        raise HTTPException(status_code=404, detail="ΓΕΜΗ company not found")
    return {
        "entity_id": str(result.entity_id),
        "snapshot_id": str(result.snapshot_id) if result.snapshot_id else None,
        "wrote_new_snapshot": result.wrote_new_snapshot,
    }


@router.get("/{company_id}", response_model=CompanySummaryResponse)
async def get_company(company_id: str, conn: AsyncConnection = Depends(get_conn)) -> CompanySummaryResponse:
    cid = parse_uuid_or_422(company_id, label="company id")

    entity_row = (await conn.execute(select(entities).where(entities.c.id == cid))).first()
    if entity_row is None:
        raise HTTPException(status_code=404, detail=f"No entity found for id {company_id}")

    vat = await load_entity_vat(conn, cid)

    # Tenders won, once each, at the company's own amounts and each contract's latest
    # version; the sum of every supplier record counted payment orders and amendments.
    won = await company_record(conn, str(cid), breakdowns=False)

    snapshot = (
        await conn.execute(
            select(
                entity_company_snapshots.c.legal_form,
                entity_company_snapshots.c.company_status,
            ).where(
                entity_company_snapshots.c.entity_id == cid,
                entity_company_snapshots.c.is_current.is_(True),
            )
        )
    ).first()

    return CompanySummaryResponse(
        id=str(cid),
        name=entity_row.canonical_name,
        vat=vat,
        legal_form=snapshot.legal_form if snapshot else None,
        company_status=snapshot.company_status if snapshot else None,
        total_public_sector_value=won["value"],
        contract_count=won["tenders"],
    )


@router.get("/{company_id}/contracts", response_model=CompanyContractsResponse)
async def get_company_contracts(
    company_id: str,
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    conn: AsyncConnection = Depends(get_conn),
) -> CompanyContractsResponse:
    """The company's awards and contracts, newest first, one page at a time.
    Payments are left out: they repeat the contracts they pay."""
    cid = parse_uuid_or_422(company_id, label="company id")

    own_acts = (
        select(act_parties.c.act_id)
        .join(procurement_acts, procurement_acts.c.id == act_parties.c.act_id)
        .where(
            act_parties.c.entity_id == cid,
            act_parties.c.party_role.in_(("SUPPLIER", "CONTRACTOR")),
            procurement_acts.c.act_type != "PAYMENT",
        )
        .distinct()
        .subquery()
    )
    total = (await conn.execute(select(func.count()).select_from(own_acts))).scalar_one()
    newest = func.coalesce(
        procurement_acts.c.decision_date,
        procurement_acts.c.start_date,
        procurement_acts.c.publication_date,
        procurement_acts.c.submission_date,
    )
    act_rows = (
        await conn.execute(
            select(procurement_acts)
            .join(own_acts, own_acts.c.act_id == procurement_acts.c.id)
            .order_by(newest.desc().nulls_last(), procurement_acts.c.id)
            .limit(limit)
            .offset(offset)
        )
    ).all()

    # A list: no summary or documents per row (25 of them took 40 s with them).
    contracts = [await build_contract_response(conn, act_row, with_publication=False) for act_row in act_rows]
    return CompanyContractsResponse(company_id=str(cid), contracts=contracts, total=total, limit=limit, offset=offset)


@router.get("/{company_id}/web-intel")
async def get_company_web_intel(
    company_id: str,
    conn: AsyncConnection = Depends(get_conn),
    _: AuthenticatedUser = Depends(get_current_user),
) -> dict:
    """Own website (with facts and their evidence), media mentions and ΓΕΜΗ
    filings collected by `services/web_intel`. Empty sections mean not
    crawled yet or nothing found, never a guess."""
    cid = parse_uuid_or_422(company_id, label="company id")
    exists = (await conn.execute(select(entities.c.id).where(entities.c.id == cid))).first()
    if exists is None:
        raise HTTPException(status_code=404, detail=f"No entity found for id {company_id}")
    intel = await company_web_intel(conn, cid)
    return jsonable_encoder({
        "company_id": str(cid),
        "website": intel.website,
        "facts": intel.facts,
        "media": intel.media,
        "media_total": intel.media_total,
        "filings": intel.filings,
        "financial_years": intel.financial_years,
    })


@router.get("/{company_id}/head-to-head")
async def get_company_head_to_head(
    company_id: str,
    cpv: str | None = Query(default=None, pattern=r"^\d{2,8}$", description="CPV prefix, such as 331"),
    limit: int = Query(default=15, ge=1, le=50),
    conn: AsyncConnection = Depends(get_conn),
    _: AuthenticatedUser = Depends(get_current_user),
) -> dict:
    """Rivals met in tenders whose award decision lists the bidders: who won,
    with the decision, page and quote. Tenders with several winners count as
    met, not as won or lost. Partial coverage by nature."""
    cid = parse_uuid_or_422(company_id, label="company id")
    exists = (await conn.execute(select(entities.c.id).where(entities.c.id == cid))).first()
    if exists is None:
        raise HTTPException(status_code=404, detail=f"No entity found for id {company_id}")
    return jsonable_encoder(await company_head_to_head(conn, cid, cpv_prefix=cpv, limit=limit))
