"""Per-CPV market view: who wins and who takes buyers from whom (backlog W-05).

Public procurement data, like the other analytics routers: no workspace scope.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from services.analytics.cpv_market import compute_cpv_market, validate_market_filters
from services.analytics.head_to_head import market_head_to_head

from ..db import get_conn

router = APIRouter(prefix="/v1/markets", tags=["markets"])

# Accents and the final sigma do not matter when searching Greek names.
_ACCENTED, _UNACCENTED = "άέήίόύώϊϋΐΰς", "αεηιουωιυιυσ"
_PLAIN = str.maketrans(_ACCENTED, _UNACCENTED)


@router.get("/cpv-search", response_model=list[dict[str, str]])
async def cpv_search(
    q: str = Query(min_length=2, max_length=80, description="Digits of a CPV code or words of its Greek name"),
    conn: AsyncConnection = Depends(get_conn),
) -> list[dict[str, str]]:
    """CPV codes for a picker: by code prefix or by words of the Greek name,
    broader codes first. `prefix` is the code without its trailing zeros, as
    the market page takes it."""
    text = q.strip()
    digits = "".join(ch for ch in text if ch.isdigit())
    if digits and len(digits) == len(text.replace("-", "").replace(" ", "")):
        where, params = "code LIKE :code", {"code": f"{digits[:8]}%"}
    else:
        words = [word.translate(_PLAIN) for word in text.lower().split() if len(word) >= 2][:5]
        if not words:
            return []
        plain = f"translate(lower(description_el), '{_ACCENTED}', '{_UNACCENTED}')"
        where = " AND ".join(f"{plain} LIKE :w{i}" for i in range(len(words)))
        params = {f"w{i}": f"%{word}%" for i, word in enumerate(words)}
    rows = (await conn.execute(sa.text(
        f"""
        SELECT code, description_el, RTRIM(code, '0') AS trimmed
        FROM cpv_codes
        WHERE description_el IS NOT NULL AND {where}
        ORDER BY LENGTH(RTRIM(code, '0')), code
        LIMIT 12
        """
    ), params)).mappings().all()
    return [
        {"code": row["code"], "prefix": row["trimmed"].ljust(2, "0"), "label": row["description_el"]}
        for row in rows
    ]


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
