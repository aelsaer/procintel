"""GET /v1/buyers/{id}, GET /v1/buyers/{id}/suppliers — description.txt
§5.2, §30.1. A thin first cut of buyer intelligence: total contract value
and count, and a supplier ranking by value. The fuller profile
(§5.2's CPV mix, procurement calendar, concentration, ...) is
services/analytics territory (db/marts/analytics_marts.sql), not this
endpoint — this is the direct-query baseline underneath it.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.domain.tables import entities
from packages.schemas.responses import BuyerSuppliersResponse, BuyerSummaryResponse, SupplierShareResponse

from services.analytics.market_scope import Scope
from services.analytics.payment_record import buyer_payment_record, describe
from services.analytics.payment_record import national as national_payments
from services.analytics.records import market_summary
from services.analytics.top_suppliers import VALUE, top_suppliers

from ..db import get_conn
from ..queries import load_entity_vat, parse_uuid_or_422

router = APIRouter(prefix="/v1/buyers", tags=["buyers"])

SUPPLIER_LIMIT = 100


@router.get("/{buyer_id}", response_model=BuyerSummaryResponse)
async def get_buyer(buyer_id: str, conn: AsyncConnection = Depends(get_conn)) -> BuyerSummaryResponse:
    bid = parse_uuid_or_422(buyer_id, label="buyer id")

    entity_row = (await conn.execute(select(entities).where(entities.c.id == bid))).first()
    if entity_row is None:
        raise HTTPException(status_code=404, detail=f"No entity found for id {buyer_id}")

    vat = await load_entity_vat(conn, bid)
    # Tenders, once each, at the latest version of each contract: summing every
    # contract record counted each amendment again (ΚτΠ 16.4 bn € instead of 1.79 bn €).
    overall = (await market_summary(conn, Scope(buyer_id=str(bid))))["overall"] or {}

    return BuyerSummaryResponse(
        id=str(bid),
        name=entity_row.canonical_name,
        vat=vat,
        total_contract_value=overall.get("recorded_value"),
        contract_count=overall.get("tenders") or 0,
    )


@router.get("/{buyer_id}/payment-record")
async def get_buyer_payment_record(buyer_id: str, conn: AsyncConnection = Depends(get_conn)) -> dict:
    """Does the buyer pay, and do its contracts finish: ranges from the
    source's own links, next to the country's record measured the same way."""
    bid = parse_uuid_or_422(buyer_id, label="buyer id")
    if (await conn.execute(select(entities.c.id).where(entities.c.id == bid))).first() is None:
        raise HTTPException(status_code=404, detail=f"No entity found for id {buyer_id}")
    record = await buyer_payment_record(conn, bid)
    country = national_payments()
    notes, tone = describe(record, country)
    return {"buyer_id": str(bid), "record": record.as_dict(), "country": country.as_dict() if country else None,
            "notes": notes, "tone": tone}


@router.get("/{buyer_id}/suppliers", response_model=BuyerSuppliersResponse)
async def get_buyer_suppliers(
    buyer_id: str, conn: AsyncConnection = Depends(get_conn)
) -> BuyerSuppliersResponse:
    bid = parse_uuid_or_422(buyer_id, label="buyer id")

    # Counted as the market answers count: one per tender, the supplier's own amounts,
    # no payment orders. The largest SUPPLIER_LIMIT by value, with the full count.
    rows = await top_suppliers(conn, buyer_id=str(bid), order=VALUE, limit=SUPPLIER_LIMIT, public=False)
    suppliers = [
        SupplierShareResponse(id=row["entity_id"], name=row["canonical_name"], vat=row["afm"],
                              value=row["recorded_value"], contract_count=row["contracts"])
        for row in rows
    ]
    supplier_count = rows[0]["suppliers_total"] if rows else 0

    return BuyerSuppliersResponse(buyer_id=str(bid), suppliers=suppliers, supplier_count=supplier_count)
