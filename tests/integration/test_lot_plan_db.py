"""A tender in lots, end to end: the reading lists the lots and how each money
term follows the lots chosen, the company's confirmed facts are checked for
every combination, and the reading and the verdict say which lots to bid for.

Skipped unless $DATABASE_URL points at an isolated test database.
"""

from __future__ import annotations

import json
import os
import random
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api.main import app
from apps.api.routers import company_facts as facts_router

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")

LOTS_PAGE = ("Ο διαγωνισμός χωρίζεται σε δύο τμήματα. Τμήμα 1: Λογισμικό, εκτιμώμενη αξία 30.000,00 € "
             "χωρίς ΦΠΑ. Τμήμα 2: Υποστήριξη, εκτιμώμενη αξία 10.000,00 € χωρίς ΦΠΑ.")
TERMS_PAGE = ("Ο μέσος ετήσιος γενικός κύκλος εργασιών των τριών (3) τελευταίων χρήσεων να είναι τουλάχιστον "
              "ίσος με το διπλάσιο (200%) της εκτιμώμενης αξίας, χωρίς ΦΠΑ, του τμήματος ή των τμημάτων για τα "
              "οποία υποβάλλεται προσφορά. Εγγύηση συμμετοχής ύψους 2% της εκτιμώμενης αξίας, χωρίς ΦΠΑ, του "
              "τμήματος ή των τμημάτων για τα οποία υποβάλλεται προσφορά.")
EACH_ALONE = "Μπορείτε να διεκδικήσετε: Τμήμα 1 ή Τμήμα 2, όχι και τα δύο."


def _item(kind, requirement, quote, document):
    return {"kind": kind, "requirement_type": "FINANCIAL", "requirement": requirement, "threshold": None,
            "document_id": str(document), "document_title": "Διακήρυξη", "page_number": 2, "quote": quote,
            "quote_found": "EXACT", "company_status": "UNKNOWN", "company_reason": "Επιβεβαιώστε.",
            "reserved_to": None, "lots": [], "lot_rule": "SHARE", "lot_amounts": []}


def _stored_reading(document):
    return {
        "lots": "2 τμήματα", "max_lots": None,
        "lot_list": [
            {"id": "1", "title": "Λογισμικό", "value_net": 30000, "value_gross": None,
             "document_id": str(document), "page_number": 1},
            {"id": "2", "title": "Υποστήριξη", "value_net": 10000, "value_gross": None,
             "document_id": str(document), "page_number": 1},
        ],
        "requirements": [
            _item("TURNOVER", "Μέσος ετήσιος κύκλος εργασιών: το διπλάσιο της αξίας των τμημάτων.",
                  "το διπλάσιο (200%) της εκτιμώμενης αξίας, χωρίς ΦΠΑ, του τμήματος ή των τμημάτων", document),
            _item("GUARANTEE", "Εγγύηση συμμετοχής 2% της αξίας των τμημάτων.",
                  "Εγγύηση συμμετοχής ύψους 2% της εκτιμώμενης αξίας", document),
        ],
    }


@pytest.fixture
async def tender(monkeypatch):
    engine = create_async_engine(DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1))
    ids = {name: uuid.uuid4() for name in ("tenant", "user", "buyer", "source", "tender", "notice", "document")}
    afm = "9" + "".join(random.choice("0123456789") for _ in range(8))
    token = ids["tenant"].hex[:10]
    now = datetime.now(timezone.utc)
    deadline = now + timedelta(days=30)
    monkeypatch.setenv("PROCINTEL_DEV_AUTH", "true")
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(ids["tenant"]))
    monkeypatch.setenv("PROCINTEL_DEV_EMAIL", f"{token}@example.test")

    async def rescore(tenant):
        return None

    monkeypatch.setattr(facts_router, "process_scoring_job_by_tenant", rescore)
    params = dict(ids, afm=afm, token=token, now=now, deadline=deadline, today=now.date(),
                  reading=json.dumps(_stored_reading(ids["document"]), ensure_ascii=False),
                  lots_page=LOTS_PAGE, terms_page=TERMS_PAGE)
    statements = [
        "INSERT INTO tenants (id, name, plan) VALUES (:tenant, :token, 'PROFESSIONAL')",
        "INSERT INTO users (id, email) VALUES (:user, :token || '-owner@example.test')",
        "INSERT INTO business_profiles (id, tenant_id, company_name, cpv_prefixes, keywords, nuts_codes, "
        "classification_version, company_afm) VALUES (gen_random_uuid(), :tenant, :token, ARRAY['72000000'], "
        "ARRAY[]::text[], ARRAY[]::text[], 1, :afm)",
        "INSERT INTO entities (id, entity_type, canonical_name, normalized_name, country_code) VALUES "
        "(:buyer, 'PUBLIC_BODY', 'ΔΗΜΟΣ ' || :token, 'δημος ' || :token, 'GR')",
        "INSERT INTO source_records (id, source_system, resource_type, source_native_id, content_sha256, payload_uri, "
        "fetched_at, license_code, attribution_text, parse_status) VALUES (:source, 'KHMDHS', 'notice', :token, "
        "md5(:token) || md5(:token), 'test://' || :token, :now, 'TEST', 'Lots fixture', 'PARSED')",
        "INSERT INTO procurement_processes (id, public_id, title, buyer_entity_id) VALUES "
        "(:tender, :token || '-lots', 'Λογισμικό και υποστήριξη ' || :token, :buyer)",
        "INSERT INTO procurement_acts (id, process_id, act_type, title, submission_date, publication_date, "
        "source_record_id, submission_deadline, amount_net) VALUES "
        "(:notice, :tender, 'NOTICE', 'Λογισμικό και υποστήριξη ' || :token, CAST(:today AS date), "
        "CAST(:today AS date), :source, :deadline, 40000)",
        "INSERT INTO documents (id, act_id, source_record_id, document_type, object_uri, sha256, "
        "text_extraction_status, title) VALUES (:document, :notice, :source, 'KHMDHS_NOTICE_PDF', "
        "'test://' || :token, md5(:token) || md5('d' || :token), 'TEXT_LAYER', 'Διακήρυξη')",
        "INSERT INTO document_pages (document_id, page_number, text, extraction_method) "
        "VALUES (:document, 1, :lots_page, 'TEXT_LAYER'), (:document, 2, :terms_page, 'TEXT_LAYER')",
        "INSERT INTO tender_requirement_readings (tenant_id, process_id, status, finished_at, pages_total, "
        "pages_read, model, result) VALUES (:tenant, :tender, 'READ', :now, 2, 2, 'test-model', CAST(:reading AS jsonb))",
    ]
    async with engine.begin() as conn:
        for statement in statements:
            await conn.execute(sa.text(statement), params)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api:
            yield api, ids, deadline
    finally:
        async with engine.begin() as conn:
            for statement in (
                "DELETE FROM audit_log WHERE tenant_id = :tenant",
                "DELETE FROM company_facts WHERE tenant_id = :tenant",
                "DELETE FROM tender_verdicts WHERE tenant_id = :tenant",
                "DELETE FROM opportunity_score_jobs WHERE tenant_id = :tenant",
                "DELETE FROM tender_requirement_readings WHERE tenant_id = :tenant",
                "DELETE FROM document_pages WHERE document_id = :document",
                "DELETE FROM documents WHERE id = :document",
                "DELETE FROM procurement_acts WHERE id = :notice",
                "DELETE FROM process_members WHERE process_id = :tender",
                "DELETE FROM procurement_processes WHERE id = :tender",
                "DELETE FROM entities WHERE id = :buyer",
                "DELETE FROM source_records WHERE id = :source",
            ):
                await conn.execute(sa.text(statement), ids)
        await engine.dispose()


async def _turnover(api, deadline, amount):
    for year in range(deadline.year - 8, deadline.year + 1):
        created = await api.post("/v1/company-facts", json=dict(
            category="TURNOVER", title=f"Κύκλος εργασιών {year}", value="Ισολογισμός", amount_eur=f"{amount}.00",
            period_year=year, valid_from=f"{year}-12-31"))
        assert created.status_code == 201, created.text


async def _reading(api, ids):
    reading = await api.get(f"/v1/requirement-readings/{ids['tender']}")
    assert reading.status_code == 200, reading.text
    return reading.json()


async def _can_bid(api, ids):
    verdict = await api.get(f"/v1/bid-reports/{ids['tender']}/verdict")
    assert verdict.status_code == 200, verdict.text
    return next(answer for answer in verdict.json()["answers"] if answer["key"] == "can_bid")["answer"]


async def test_each_lot_alone_but_not_both_and_the_verdict_says_so(tender):
    api, ids, deadline = tender

    # Before any fact: the lots are listed, nothing is decided.
    before = await _reading(api, ids)
    assert [(lot["id"], lot["value_net"]) for lot in before["lot_list"]] == [("1", 30000), ("2", 10000)]
    assert [item["lot_rule"] for item in before["requirements"]] == ["SHARE", "SHARE"]
    assert {item["check"]["status"] for item in before["requirements"]} == {"UNREVIEWED"}
    assert before["lot_plan"]["sentence"].startswith("Δεν μπορούμε ακόμη")

    # Turnover 70.000 a year and a 700 € bank limit: each lot alone (60.000 / 600 and 20.000 / 200),
    # not both (80.000 / 800).
    await _turnover(api, deadline, 70000)
    limit = await api.post("/v1/company-facts", json=dict(
        category="GUARANTEE", title="Όριο εγγυητικών επιστολών", value="Τράπεζα", amount_eur="700.00",
        valid_from="2026-01-01"))
    assert limit.status_code == 201, limit.text

    after = await _reading(api, ids)
    plan = after["lot_plan"]
    assert plan["sentence"] == EACH_ALONE
    assert {tuple(combo["lots"]): combo["status"] for combo in plan["combinations"]} == {
        ("1",): "MET", ("2",): "MET", ("1", "2"): "NOT_MET"}
    both = next(combo for combo in plan["combinations"] if combo["lots"] == ["1", "2"])
    assert both["net"] == 40000 and any("κάτω από το όριο" in reason for reason in both["reasons"])
    turnover, guarantee = (item["check"] for item in after["requirements"])
    assert (turnover["status"], turnover["by"], turnover["reason"]) == ("MET", "FACTS", EACH_ALONE)
    assert len(turnover["facts"]) == 4
    assert (guarantee["status"], guarantee["by"]) == ("MET", "FACTS")

    can_bid = await _can_bid(api, ids)
    assert EACH_ALONE in can_bid, can_bid
    assert "Δεν καλύπτετε" not in can_bid and "Κύκλος" not in can_bid, can_bid


async def test_a_turnover_short_for_every_lot_is_a_gap(tender):
    api, ids, deadline = tender
    await _turnover(api, deadline, 15000)

    reading = await _reading(api, ids)
    assert reading["lot_plan"]["sentence"] == "Δεν καλύπτετε τους οικονομικούς όρους ούτε για ένα τμήμα μόνο του."
    turnover, guarantee = (item["check"] for item in reading["requirements"])
    assert turnover["status"] == "MISSING" and turnover["reason"].startswith("Ούτε για ένα τμήμα μόνο του:")
    # No bank limit entered: the guarantee stays to confirm, never "not met".
    assert guarantee["status"] == "UNREVIEWED"

    can_bid = await _can_bid(api, ids)
    assert "Δεν καλύπτετε" in can_bid and "Μπορείτε να διεκδικήσετε" not in can_bid, can_bid
