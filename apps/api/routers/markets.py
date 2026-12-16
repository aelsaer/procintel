"""Per-CPV market view: who wins and who takes buyers from whom (backlog W-05).

Public procurement data, like the other analytics routers: no workspace scope.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from sqlalchemy.ext.asyncio import AsyncConnection

from services.analytics.cpv_market import compute_cpv_market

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
