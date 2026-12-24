"""The markets page picker: CPV codes by digits or by Greek words, accents ignored."""

from __future__ import annotations

import os
import uuid

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api.main import app

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


async def test_cpv_search_by_code_and_by_greek_words() -> None:
    engine = create_async_engine((DATABASE_URL or "").replace("postgresql://", "postgresql+asyncpg://", 1))
    # A made-up division so the test does not depend on the CPV list being loaded.
    division = f"0{uuid.uuid4().int % 9 + 1}"
    token = uuid.uuid4().hex[:6]
    rows = [
        (f"{division}000000", f"Δοκιμαστικές Υπηρεσίες {token}"),
        (f"{division}100000", f"Υπηρεσίες καθαρισμού γραφείων {token}"),
        (f"{division}110000", f"Καθαρισμός παραθύρων {token}"),
    ]
    try:
        async with engine.begin() as conn:
            for code, label in rows:
                await conn.execute(sa.text(
                    """
                    INSERT INTO cpv_codes (code, prefix_2, prefix_3, prefix_4, prefix_5, description_el)
                    VALUES (:code, LEFT(:code, 2), LEFT(:code, 3), LEFT(:code, 4), LEFT(:code, 5), :label)
                    ON CONFLICT (code) DO UPDATE SET description_el = EXCLUDED.description_el
                    """
                ), {"code": code, "label": label})

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            by_code = (await client.get("/v1/markets/cpv-search", params={"q": division})).json()
            ours = [row for row in by_code if row["code"].startswith(division) and token in row["label"]]
            # Broader codes first, each with the prefix the market page takes.
            assert [row["prefix"] for row in ours] == [division, f"{division}1", f"{division}11"]

            # Words in any case, without accents, find the Greek name.
            by_words = (await client.get("/v1/markets/cpv-search", params={"q": f"ΚΑΘΑΡΙΣΜΟΥ {token}"})).json()
            assert {row["code"] for row in by_words} == {f"{division}100000"}

            assert (await client.get("/v1/markets/cpv-search", params={"q": "x"})).status_code == 422
    finally:
        async with engine.begin() as conn:
            await conn.execute(sa.text("DELETE FROM cpv_codes WHERE code = ANY(:codes)"), {"codes": [code for code, _ in rows]})
        await engine.dispose()
