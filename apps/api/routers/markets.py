"""Per-CPV market view: who wins and who takes buyers from whom (backlog W-05).

Public procurement data, like the other analytics routers: no workspace scope.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from sqlalchemy.ext.asyncio import AsyncConnection

from services.analytics.cpv_market import compute_cpv_market, validate_market_filters
from services.analytics.head_to_head import market_head_to_head

from ..db import get_conn

router = APIRouter(prefix="/v1/markets", tags=["markets"])


@router.get("/cpv/{cpv_prefix}", response_model=dict[str, Any])
async def cpv_market(
    cpv_prefix: str,
    nuts: str | None = Query(default=None, max_length=5, description="NUTS prefix such as EL43"),
    years: int = Query(default=3, ge=1, le=10),
    as_of: date | None = Query(default=None),
    conn: AsyncConnection = Depends(get_conn),
) -> dict[str, Any]:
    try:
        market = await compute_cpv_market(conn, cpv_prefix, nuts=nuts, years=years, as_of=as_of)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return jsonable_encoder(market)


@router.get("/cpv/{cpv_prefix}/head-to-head", response_model=dict[str, Any])
async def cpv_head_to_head(
    cpv_prefix: str,
    nuts: str | None = Query(default=None, max_length=5, description="NUTS prefix such as EL43"),
    limit: int = Query(default=15, ge=1, le=50),
    conn: AsyncConnection = Depends(get_conn),
) -> dict[str, Any]:
    """Who beat whom in this market, from award decisions that list the bidders."""
    try:
        cpv_prefix, nuts = validate_market_filters(cpv_prefix, nuts)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return jsonable_encoder(await market_head_to_head(conn, cpv_prefix=cpv_prefix, nuts=nuts, limit=limit))
