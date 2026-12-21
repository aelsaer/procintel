"""Reading the own company's filed statements: the filings are listed first
when none are stored, the latest statements are read once, and a later
statement's figures replace an earlier one's for the same year."""

from __future__ import annotations

import argparse
import os
import random
import uuid
from decimal import Decimal

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

import services.web_intel.financials as financials
from packages.domain.tables import company_filings, company_financials, entities, entity_identifiers
from services.ingestion.connectors.khmdhs.afm import valid_greek_afm
from services.web_intel.cli import run_financials
from services.web_intel.financials import YearFigures

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


def valid_afm() -> str:
    while True:
        head = "".join(random.choice("0123456789") for _ in range(8))
        number = head + str(sum(int(d) * 2 ** (8 - i) for i, d in enumerate(head)) % 11 % 10)
        if valid_greek_afm(number):
            return number


class Documents:
    def __init__(self, body: dict) -> None:
        self.body = body


class FakeGemi:
    """Two statements (2025 and 2024) and a board filing; the 2023 one is scanned."""

    def __init__(self, token: str) -> None:
        self.token = token
        self.downloads: list[str] = []
        self.listings = 0

    def url(self, element: str) -> str:
        return f"https://opendata-api.businessportal.gr/api/opendata/v1/downloadFile?elementId={self.token}{element}"

    async def get_company_documents(self, gemi_number: str) -> Documents:
        self.listings += 1
        decision = lambda ref, subject, decided, url: {  # noqa: E731
            "kak": ref, "decisionSubject": subject, "dateAssemblyDecided": decided,
            "dateAnnounced": decided, "assemblyDecisionUrl": url,
        }
        return Documents({"decision": [
            decision(f"{self.token}-25", "Έγκριση ισολογισμού χρήσης", "2026-09-16", self.url("25")),
            decision(f"{self.token}-24", "Έγκριση ισολογισμού χρήσης", "2025-09-10", self.url("24")),
            decision(f"{self.token}-23", "Έγκριση ισολογισμού χρήσης", "2024-10-30", self.url("23")),
            decision(f"{self.token}-b", "Εκλογή μελών διοικητικού συμβουλίου", "2025-01-10", self.url("b")),
        ]})

    async def download_document(self, url: str) -> bytes:
        self.downloads.append(url)
        return url.encode()


def fake_read_statement(payload: bytes) -> list[YearFigures]:
    year = int(payload.decode()[-2:]) + 2000
    if year == 2023:
        return []  # a scanned statement
    restated = Decimal("1") if year == 2025 else Decimal("0")
    return [
        YearFigures(year, turnover=Decimal(year * 100), other_income=Decimal(0),
                    profit_before_tax=Decimal(year * 10)),
        YearFigures(year - 1, turnover=Decimal((year - 1) * 100) + restated, other_income=Decimal(0),
                    profit_before_tax=Decimal((year - 1) * 10)),
    ]


async def test_the_own_companys_statements_are_listed_read_and_kept_latest_first(monkeypatch) -> None:
    engine = create_async_engine((DATABASE_URL or "").replace("postgresql://", "postgresql+asyncpg://", 1))
    tenant, company = uuid.uuid4(), uuid.uuid4()
    token, afm = uuid.uuid4().hex[:8], valid_afm()
    gemi = FakeGemi(token)
    monkeypatch.setattr(financials, "read_statement", fake_read_statement)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("INSERT INTO tenants (id, name, plan) VALUES (:id, :name, 'PROFESSIONAL')"),
                               {"id": tenant, "name": token})
            await conn.execute(sa.text(
                """
                INSERT INTO business_profiles (id, tenant_id, company_name, cpv_prefixes, keywords, company_afm)
                VALUES (gen_random_uuid(), :tenant, :name, ARRAY['72'], ARRAY[]::text[], :afm)
                """), {"tenant": tenant, "name": token, "afm": afm})
            await conn.execute(entities.insert().values(
                id=company, entity_type="COMPANY", canonical_name=f"ΔΟΚΙΜΗ {token} ΙΚΕ",
                normalized_name=f"δοκιμη {token} ικε",
            ))
            await conn.execute(entity_identifiers.insert(), [
                {"id": uuid.uuid4(), "entity_id": company, "scheme": "AFM", "value_raw": afm, "value_normalized": afm,
                 "country_code": "GR", "confidence": 1, "identifier_valid": True, "match_eligibility": "ELIGIBLE"},
                {"id": uuid.uuid4(), "entity_id": company, "scheme": "GEMI", "value_raw": f"9{token}",
                 "value_normalized": f"9{token}", "country_code": "GR", "confidence": 1, "identifier_valid": True,
                 "match_eligibility": "ELIGIBLE"},
            ])

        args = argparse.Namespace(entity_id=[company], statements=2, refresh=False)
        first = await run_financials(engine, args, client=gemi)
        assert gemi.listings == 1
        assert first["statements_read"] == 2 and first["years_saved"] >= 3
        async with engine.connect() as conn:
            rows = {row.fiscal_year: row for row in (await conn.execute(
                sa.select(company_financials).where(company_financials.c.entity_id == company))).all()}
            kinds = set((await conn.execute(sa.select(company_filings.c.kind).where(
                company_filings.c.entity_id == company))).scalars())
        assert set(rows) == {2025, 2024, 2023}
        # 2024 appears in both statements: the 2025 statement's (restated) figure wins.
        assert rows[2024].turnover == Decimal(2024 * 100 + 1) and rows[2024].statement_year == 2025
        assert rows[2023].statement_year == 2024
        assert "FINANCIAL_STATEMENTS" in kinds

        # The requirement reader is told the turnover instead of "not known".
        from datetime import date

        from services.intelligence.requirement_reader import company_facts

        async with engine.connect() as conn:
            facts = await company_facts(conn, [str(company)], today=date(2026, 12, 20))
        assert "Κύκλος εργασιών από τους ισολογισμούς στο ΓΕΜΗ: 2025: 202.500 €" in facts
        assert "Μέσος όρος 2023–2025" in facts
        assert "Δεν είναι γνωστά: κύκλος εργασιών" not in facts

        # Nothing new to read: no listing, no download.
        downloads = len(gemi.downloads)
        again = await run_financials(engine, args, client=gemi)
        assert gemi.listings == 1 and len(gemi.downloads) == downloads
        assert again["statements_read"] == 0

        # The daily run lists the filings again only while last year's statement
        # is missing: the 2025 one is stored, so not before 2027.
        from services.web_intel import store

        daily = argparse.Namespace(entity_id=[company], statements=2, refresh=False, refresh_when_due=True)
        await run_financials(engine, daily, client=gemi)
        assert gemi.listings == 1
        async with engine.connect() as conn:
            assert not await store.statement_due(conn, company, today=date(2026, 12, 20))
            assert await store.statement_due(conn, company, today=date(2027, 3, 1))
            assert await store.statement_due(conn, uuid.uuid4(), today=date(2026, 12, 20))

        # With three statements asked for, the scanned one gives nothing and changes nothing.
        third = await run_financials(engine, argparse.Namespace(entity_id=[company], statements=3, refresh=False),
                                     client=gemi)
        assert third["statements_unreadable"] == 1
    finally:
        async with engine.begin() as conn:
            await conn.execute(sa.delete(company_financials).where(company_financials.c.entity_id == company))
            await conn.execute(sa.delete(company_filings).where(company_filings.c.entity_id == company))
            await conn.execute(sa.delete(entity_identifiers).where(entity_identifiers.c.entity_id == company))
            await conn.execute(sa.text("DELETE FROM business_profiles WHERE tenant_id = :t"), {"t": tenant})
            await conn.execute(sa.delete(entities).where(entities.c.id == company))
        await engine.dispose()
