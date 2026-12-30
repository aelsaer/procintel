"""The company facts register, end to end: public records suggest facts, the
workspace confirms them, the read terms of a tender are checked against the
confirmed facts, and the verdict and the decision desk see the same result.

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
from apps.api.routers import company_facts as router

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")

PAGE = (
    "2.2.3 Καταλληλότητα: οι προσφέροντες είναι εγγεγραμμένοι στο οικείο Επιμελητήριο ή στο ΓΕΜΗ. "
    "2.2.5 Μέσος ετήσιος γενικός κύκλος εργασιών των τριών (3) τελευταίων χρήσεων τουλάχιστον 200.000,00 €. "
    "2.2.6 Δύο (2) συναφή έργα. 2.2.7 Πιστοποίηση ISO 9001:2015 σε ισχύ. "
    "Εγγύηση συμμετοχής 2% της εκτιμώμενης αξίας."
)


def _item(kind, requirement_type, requirement, quote, threshold=None, status="UNKNOWN", document=None):
    return {"kind": kind, "requirement_type": requirement_type, "requirement": requirement, "threshold": threshold,
            "document_id": str(document), "document_title": "Διακήρυξη", "page_number": 2, "quote": quote,
            "quote_found": "EXACT", "company_status": status, "company_reason": "Επιβεβαιώστε.", "reserved_to": None}


def _reading(document):
    return {"requirements": [
        _item("REGISTRATION", "ELIGIBILITY", "Εγγραφή στο οικείο Επιμελητήριο ή στο ΓΕΜΗ.",
              "εγγεγραμμένοι στο οικείο Επιμελητήριο ή στο ΓΕΜΗ", status="MET", document=document),
        _item("TURNOVER", "FINANCIAL", "Μέσος ετήσιος γενικός κύκλος εργασιών των τριών (3) τελευταίων χρήσεων.",
              "κύκλος εργασιών των τριών (3) τελευταίων χρήσεων τουλάχιστον 200.000,00 €", threshold="≥ 200.000 €",
              document=document),
        _item("EXPERIENCE", "TECHNICAL", "Δύο (2) συναφή έργα.", "Δύο (2) συναφή έργα", document=document),
        _item("CERTIFICATE", "CERTIFICATE", "Πιστοποίηση ISO 9001:2015 σε ισχύ.", "ISO 9001:2015 σε ισχύ",
              document=document),
        _item("GUARANTEE", "FINANCIAL", "Εγγύηση συμμετοχής.", "Εγγύηση συμμετοχής 2% της εκτιμώμενης αξίας",
              threshold="2% της αξίας", document=document),
    ]}


@pytest.fixture
async def workspace(monkeypatch):
    engine = create_async_engine(DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1))
    ids = {name: uuid.uuid4() for name in (
        "tenant", "other", "user", "company", "buyer", "source", "tender", "notice", "past", "contract", "document",
        "certificate",
    )}
    afm = "9" + "".join(random.choice("0123456789") for _ in range(8))
    token = ids["tenant"].hex[:10]
    now = datetime.now(timezone.utc)
    deadline = now + timedelta(days=30)
    monkeypatch.setenv("PROCINTEL_DEV_AUTH", "true")
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(ids["tenant"]))
    monkeypatch.setenv("PROCINTEL_DEV_EMAIL", f"{token}@example.test")
    rescored: list[uuid.UUID] = []

    async def record(tenant):
        rescored.append(tenant)

    # The rescoring itself is the scoring worker's; here only that it was asked for.
    monkeypatch.setattr(router, "process_scoring_job_by_tenant", record)
    params = dict(ids, afm=afm, token=token, now=now, deadline=deadline, today=now.date(),
                  reading=json.dumps(_reading(ids["document"]), ensure_ascii=False), page=PAGE)
    statements = [
        "INSERT INTO tenants (id, name, plan) VALUES (:tenant, :token, 'PROFESSIONAL'), "
        "(:other, :token || '-other', 'PROFESSIONAL')",
        "INSERT INTO users (id, email) VALUES (:user, :token || '-owner@example.test')",
        "INSERT INTO business_profiles (id, tenant_id, company_name, cpv_prefixes, keywords, nuts_codes, "
        "classification_version, company_afm) VALUES (gen_random_uuid(), :tenant, :token, ARRAY['72000000'], "
        "ARRAY[]::text[], ARRAY[]::text[], 1, :afm)",
        "INSERT INTO entities (id, entity_type, canonical_name, normalized_name, country_code) VALUES "
        "(:company, 'COMPANY', 'ALPHA ' || :token, 'alpha ' || :token, 'GR'), "
        "(:buyer, 'PUBLIC_BODY', 'ΔΗΜΟΣ ' || :token, 'δημος ' || :token, 'GR')",
        "INSERT INTO entity_identifiers (entity_id, scheme, value_raw, value_normalized) "
        "VALUES (:company, 'AFM', :afm, :afm)",
        "INSERT INTO entity_company_snapshots (entity_id, legal_form, company_status, gemi_number, "
        "gemi_registration_date, observed_at, valid_from, is_current) "
        "VALUES (:company, 'ΙΚΕ', 'ACTIVE', '123456', DATE '2013-06-05', :now, :now, TRUE)",
        # Every year a three-year term could mean has a filed turnover of 500.000 €.
        "INSERT INTO company_financials (entity_id, fiscal_year, statement_year, turnover) "
        "SELECT CAST(:company AS uuid), year, year, 500000 FROM generate_series(EXTRACT(YEAR FROM CAST(:deadline AS timestamptz))::int - 8, "
        "EXTRACT(YEAR FROM CAST(:deadline AS timestamptz))::int) AS year",
        "INSERT INTO tenant_certificates (id, tenant_id, title, certificate_type, issuer, issued_at, expires_at, "
        "created_by) VALUES (:certificate, :tenant, 'ISO 9001:2015', 'ISO', 'TÜV', DATE '2024-01-10', "
        "CAST(:today AS date) + 900, :user)",
        "INSERT INTO source_records (id, source_system, resource_type, source_native_id, content_sha256, payload_uri, "
        "fetched_at, license_code, attribution_text, parse_status) VALUES (:source, 'KHMDHS', 'notice', :token, "
        "md5(:token) || md5(:token), 'test://' || :token, :now, 'TEST', 'Facts fixture', 'PARSED')",
        "INSERT INTO procurement_processes (id, public_id, title, buyer_entity_id) VALUES "
        "(:tender, :token || '-tender', 'Λογισμικό ' || :token, :buyer), "
        "(:past, :token || '-past', 'Παλιό έργο ' || :token, :buyer)",
        "INSERT INTO procurement_acts (id, process_id, act_type, title, submission_date, publication_date, "
        "source_record_id, submission_deadline, amount_net) VALUES "
        "(:notice, :tender, 'NOTICE', 'Λογισμικό ' || :token, CAST(:today AS date), CAST(:today AS date), :source, "
        ":deadline, 100000), "
        "(:contract, :past, 'CONTRACT', 'Ανάπτυξη πύλης ' || :token, CAST(:today AS date) - 200, "
        "CAST(:today AS date) - 200, :source, NULL, 80000)",
        "INSERT INTO act_parties (act_id, entity_id, party_role) VALUES (:contract, :company, 'CONTRACTOR')",
        "INSERT INTO documents (id, act_id, source_record_id, document_type, object_uri, sha256, "
        "text_extraction_status, title) VALUES (:document, :notice, :source, 'KHMDHS_NOTICE_PDF', "
        "'test://' || :token, md5(:token) || md5('d' || :token), 'TEXT_LAYER', 'Διακήρυξη')",
        "INSERT INTO document_pages (document_id, page_number, text, extraction_method) "
        "VALUES (:document, 2, :page, 'TEXT_LAYER')",
        "INSERT INTO tender_requirement_readings (tenant_id, process_id, status, finished_at, pages_total, "
        "pages_read, model, result) VALUES (:tenant, :tender, 'READ', :now, 2, 2, 'test-model', CAST(:reading AS jsonb))",
    ]
    async with engine.begin() as conn:
        for statement in statements:
            await conn.execute(sa.text(statement), params)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api:
            yield api, engine, ids, rescored
    finally:
        async with engine.begin() as conn:
            for statement in (
                "DELETE FROM audit_log WHERE tenant_id IN (:tenant, :other)",
                "DELETE FROM fact_matches WHERE tenant_id IN (:tenant, :other)",
                "DELETE FROM company_facts WHERE tenant_id IN (:tenant, :other)",
                "DELETE FROM tender_verdicts WHERE tenant_id IN (:tenant, :other)",
                "DELETE FROM opportunity_score_jobs WHERE tenant_id IN (:tenant, :other)",
                "DELETE FROM tender_requirement_readings WHERE tenant_id IN (:tenant, :other)",
                "DELETE FROM bid_journal WHERE tenant_id IN (:tenant, :other)",
                "DELETE FROM bid_requirements WHERE bid_workspace_id IN "
                "(SELECT id FROM bid_workspaces WHERE tenant_id IN (:tenant, :other))",
                "DELETE FROM bid_workspaces WHERE tenant_id IN (:tenant, :other)",
                "DELETE FROM tenant_certificates WHERE tenant_id = :tenant",
                "DELETE FROM document_pages WHERE document_id = :document",
                "DELETE FROM documents WHERE id = :document",
                "DELETE FROM act_parties WHERE act_id IN (:notice, :contract)",
                "DELETE FROM procurement_acts WHERE id IN (:notice, :contract)",
                "DELETE FROM process_members WHERE process_id IN (:tender, :past)",
                "DELETE FROM procurement_processes WHERE id IN (:tender, :past)",
                "DELETE FROM company_financials WHERE entity_id = :company",
                "DELETE FROM entity_company_snapshots WHERE entity_id = :company",
                "DELETE FROM entity_identifiers WHERE entity_id = :company",
                "DELETE FROM entities WHERE id IN (:company, :buyer)",
                "DELETE FROM source_records WHERE id = :source",
            ):
                await conn.execute(sa.text(statement), ids)
        await engine.dispose()


async def _checks(api, ids):
    reading = await api.get(f"/v1/requirement-readings/{ids['tender']}")
    assert reading.status_code == 200, reading.text
    return {item["kind"]: item["check"] for item in reading.json()["requirements"]}


async def _verdicts(engine, ids):
    async with engine.connect() as conn:
        return (await conn.execute(sa.text("SELECT count(*) FROM tender_verdicts WHERE tenant_id = :tenant"),
                                   ids)).scalar_one()


async def _stale_verdict(engine, ids):
    async with engine.begin() as conn:
        await conn.execute(sa.text("""
            INSERT INTO tender_verdicts (tenant_id, process_id, verdict, headline, decided_by, certainty)
            VALUES (:tenant, :tender, 'CONSIDER', 'Πρώτα ελέγξτε', 'REVIEW_REQUIREMENTS', 'LOW')
            ON CONFLICT DO NOTHING
        """), ids)


async def test_public_records_suggest_and_confirmed_facts_settle_the_read_terms(workspace):
    api, engine, ids, rescored = workspace

    # Before any fact: every read term is for the owner to confirm, with what to add.
    checks = await _checks(api, ids)
    assert {kind: check["status"] for kind, check in checks.items()} == dict.fromkeys(checks, "UNREVIEWED")
    assert "ΓΕΜΗ" in checks["REGISTRATION"]["reason"] and checks["REGISTRATION"]["suggested"] == "MET"
    assert "Λείπει ο κύκλος εργασιών" in checks["TURNOVER"]["reason"]
    assert "Καταχωρίστε έργα και στελέχη" in checks["EXPERIENCE"]["reason"]
    # A share of the value is worked out from the notice: 2% of 100.000 €.
    assert "2.000 €" in checks["GUARANTEE"]["reason"]

    empty = (await api.get("/v1/company-facts")).json()
    assert (empty["suggested"], empty["confirmed"], empty["facts"]) == (0, 0, [])

    # Suggestions from ΓΕΜΗ, the filed accounts, ΚΗΜΔΗΣ and the certificate library. They do not count yet.
    await _stale_verdict(engine, ids)
    suggested = await api.post("/v1/company-facts/suggest")
    assert suggested.status_code == 200, suggested.text
    assert suggested.json()["added"] == 1 + 9 + 1 + 1
    assert (await api.post("/v1/company-facts/suggest")).json()["added"] == 0
    facts = (await api.get("/v1/company-facts")).json()["facts"]
    by_category = {}
    for fact in facts:
        by_category.setdefault(fact["category"], []).append(fact)
        assert fact["status"] == "SUGGESTED"
    assert set(by_category) == {"REGISTRATION", "TURNOVER", "REFERENCE", "CERTIFICATE"}
    assert "Ενεργή" in by_category["REGISTRATION"][0]["value"]
    assert by_category["REFERENCE"][0]["source"] == "KHMDHS_CONTRACT"
    assert await _verdicts(engine, ids) == 1 and rescored == []
    assert (await _checks(api, ids))["TURNOVER"]["status"] == "UNREVIEWED"

    # A dismissed suggestion does not come back.
    reference = by_category["REFERENCE"][0]["seq"]
    assert (await api.post(f"/v1/company-facts/{reference}/retire")).json()["status"] == "RETIRED"
    assert (await api.post("/v1/company-facts/suggest")).json()["added"] == 0
    assert await _verdicts(engine, ids) == 1 and rescored == []

    # Confirming counts in every tender: the stored verdicts go and the tenders are checked again, once.
    rest = [fact["seq"] for fact in facts if fact["seq"] != reference]
    confirmed = await api.post("/v1/company-facts/confirm", json={"seqs": rest})
    assert confirmed.status_code == 200, confirmed.text
    assert len(confirmed.json()) == 11 and rescored == [ids["tenant"]]
    assert await _verdicts(engine, ids) == 0
    async with engine.connect() as conn:
        job = (await conn.execute(sa.text(
            "SELECT status, reason FROM opportunity_score_jobs WHERE tenant_id = :tenant"), ids)).one()
        audited = (await conn.execute(sa.text(
            "SELECT action, count(*) FROM audit_log WHERE tenant_id = :tenant AND object_type = 'company_fact' "
            "GROUP BY action"), ids)).all()
    assert tuple(job) == ("QUEUED", "COMPANY_FACTS_CHANGED")
    assert dict(audited) == {"company_fact.suggested": 3, "company_fact.retired": 1, "company_fact.confirmed": 11}
    assert (await api.post(f"/v1/company-facts/{rest[0]}/confirm")).status_code == 409

    # The read terms the facts can answer are settled, each citing its facts; the rest stay open.
    checks = await _checks(api, ids)
    registry = by_category["REGISTRATION"][0]["seq"]
    assert (checks["REGISTRATION"]["status"], checks["REGISTRATION"]["by"]) == ("MET", "FACTS")
    assert checks["REGISTRATION"]["facts"] == [registry]
    assert (checks["TURNOVER"]["status"], checks["TURNOVER"]["by"], len(checks["TURNOVER"]["facts"])) == (
        "MET", "FACTS", 4)
    assert (checks["CERTIFICATE"]["status"], checks["CERTIFICATE"]["by"]) == ("MET", "FACTS")
    assert (checks["EXPERIENCE"]["status"], checks["EXPERIENCE"]["by"]) == ("UNREVIEWED", None)
    assert checks["GUARANTEE"]["status"] == "UNREVIEWED"

    # The verdict asks only for what is still open.
    verdict = await api.get(f"/v1/bid-reports/{ids['tender']}/verdict")
    assert verdict.status_code == 200, verdict.text
    can_bid = next(answer for answer in verdict.json()["answers"] if answer["key"] == "can_bid")["answer"]
    assert "Επιβεβαιώστε ότι έχετε" in can_bid and "Δύο (2) συναφή έργα" in can_bid, can_bid
    assert "Κύκλος" not in can_bid and "ISO" not in can_bid and "ΓΕΜΗ" not in can_bid, can_bid

    # On the decision desk the register facts are evidence a review can cite.
    assert (await api.post(f"/v1/bids/{ids['tender']}")).status_code in {200, 201}
    desk = (await api.get(f"/v1/decisions/{ids['tender']}")).json()
    library = {fact["seq"]: fact for fact in desk["capabilities"]}
    assert library[registry]["register"] and library[registry]["valid"]
    term = next(t for t in desk["terms"] if t.get("kind") == "REGISTRATION")
    assert term["status"] == "MET" and term["proof"] == registry
    review = await api.post(f"/v1/decisions/{ids['tender']}", json=dict(
        kind="REVIEW", term=term["term"], source="Πιστοποιητικό ΓΕΜΗ", status="MET", rationale="Ενεργή εγγραφή",
        proof=registry))
    assert review.status_code == 201, review.text
    assert (await _checks(api, ids))["REGISTRATION"]["by"] == "REVIEW"

    # Withdrawing a confirmed fact counts again: the review's proof is gone, so the term is open with why.
    await _stale_verdict(engine, ids)
    assert (await api.post(f"/v1/company-facts/{registry}/retire")).status_code == 200
    assert rescored == [ids["tenant"]] * 2 and await _verdicts(engine, ids) == 0
    registration = (await _checks(api, ids))["REGISTRATION"]
    assert (registration["status"], registration["by"]) == ("UNREVIEWED", None)
    assert "τεκμήριο" in registration["reason"]
    listed = (await api.get("/v1/company-facts?retired=true")).json()["facts"]
    assert {fact["seq"]: fact["status"] for fact in listed}[registry] == "RETIRED"


async def test_a_fact_entered_by_hand_counts_at_once(workspace, monkeypatch):
    api, engine, ids, rescored = workspace
    await _stale_verdict(engine, ids)
    bad = await api.post("/v1/company-facts", json=dict(
        category="GUARANTEE", title="Όριο", value="Τράπεζα", valid_from="2026-01-01"))
    assert bad.status_code == 422
    created = await api.post("/v1/company-facts", json=dict(
        category="TURNOVER", title="Κύκλος εργασιών 2020", value="Ισολογισμός", amount_eur="250000.00",
        period_year=2020, valid_from="2020-12-31", source_url="https://example.test/2020.pdf"))
    assert created.status_code == 201, created.text
    assert created.json()["status"] == "CONFIRMED"
    assert rescored == [ids["tenant"]] and await _verdicts(engine, ids) == 0
    fact = (await api.get("/v1/company-facts")).json()["facts"][0]
    assert (fact["source"], fact["amount_eur"], fact["in_force"]) == ("MANUAL", "250000.00", True)

    # Another workspace sees none of it.
    await _stale_verdict(engine, ids)
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(ids["other"]))
    assert (await api.get("/v1/company-facts")).status_code == 409  # no ΑΦΜ in its profile
    assert (await api.post(f"/v1/company-facts/{fact['seq']}/retire")).status_code == 409
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(ids["tenant"]))
    assert await _verdicts(engine, ids) == 1
    assert (await api.get("/v1/company-facts")).json()["confirmed"] == 1


async def test_only_confirmed_facts_invalidate_verdicts_and_content_never_changes(workspace):
    _, engine, ids, _ = workspace
    insert = sa.text("""
        INSERT INTO company_facts (tenant_id, company_afm, category, title, value, valid_from, status, source,
            source_ref, created_by, confirmed_by, confirmed_at)
        VALUES (:tenant, (SELECT company_afm FROM business_profiles WHERE tenant_id = :tenant), 'OTHER', :title, 'x',
            CURRENT_DATE, :status, :source, :ref, :creator, :confirmer, :confirmed_at)
        RETURNING seq
    """)
    suggestion = dict(ids, title="Πρόταση", status="SUGGESTED", source="GEMI_REGISTRY", ref=f"t:{uuid.uuid4()}",
                      creator=None, confirmer=None, confirmed_at=None)
    await _stale_verdict(engine, ids)
    async with engine.begin() as conn:
        await conn.execute(insert, suggestion)
    assert await _verdicts(engine, ids) == 1
    async with engine.begin() as conn:
        await conn.execute(insert, dict(suggestion, title="Δηλωμένο", status="CONFIRMED", source="MANUAL", ref=None,
                                        creator=ids["user"], confirmer=ids["user"],
                                        confirmed_at=datetime.now(timezone.utc)))
    assert await _verdicts(engine, ids) == 0
    # A confirmed fact needs who confirmed it, and a suggestion its source.
    for broken in (dict(suggestion, status="CONFIRMED"), dict(suggestion, ref=None)):
        with pytest.raises(sa.exc.IntegrityError):
            async with engine.begin() as conn:
                await conn.execute(insert, broken)

    app_url = os.environ.get("PROCINTEL_APP_DATABASE_URL")
    if not app_url:
        pytest.skip("No app role URL")
    restricted = create_async_engine(app_url.replace("postgresql://", "postgresql+asyncpg://", 1))
    try:
        for workspace_id, expected in ((ids["tenant"], 2), (ids["other"], 0)):
            async with restricted.begin() as conn:
                await conn.execute(sa.text("SELECT set_config('app.tenant_id', :id, true)"), {"id": str(workspace_id)})
                assert (await conn.execute(sa.text("SELECT count(*) FROM company_facts"))).scalar_one() == expected
        with pytest.raises(sa.exc.DBAPIError):  # another workspace's row
            async with restricted.begin() as conn:
                await conn.execute(sa.text("SELECT set_config('app.tenant_id', :id, true)"), {"id": str(ids["other"])})
                await conn.execute(sa.text("""
                    INSERT INTO company_facts (tenant_id, company_afm, category, title, value, valid_from, status,
                        source, source_ref) VALUES (:tenant, '123456789', 'OTHER', 'x', 'x', CURRENT_DATE,
                        'SUGGESTED', 'GEMI_REGISTRY', 'forged')"""), ids)
        # Content is neither changed nor deleted; confirming and retiring stay possible.
        for statement in ("UPDATE company_facts SET title = 'changed'", "UPDATE company_facts SET amount_eur = 1",
                          "DELETE FROM company_facts"):
            with pytest.raises(sa.exc.DBAPIError):
                async with restricted.begin() as conn:
                    await conn.execute(sa.text("SELECT set_config('app.tenant_id', :id, true)"),
                                       {"id": str(ids["tenant"])})
                    await conn.execute(sa.text(statement))
        async with restricted.begin() as conn:
            await conn.execute(sa.text("SELECT set_config('app.tenant_id', :id, true)"), {"id": str(ids["tenant"])})
            retired = await conn.execute(sa.text(
                "UPDATE company_facts SET status = 'RETIRED', retired_at = clock_timestamp() "
                "WHERE status = 'SUGGESTED'"))
            assert retired.rowcount == 1
    finally:
        await restricted.dispose()


# --- experience and staff terms --------------------------------------------------------

ERP_TERM = "Ένα (1) έργο ERP για ΟΤΑ την τελευταία τριετία, αξίας τουλάχιστον {} €."


async def _tender(engine, ids, name, requirement, amount):
    """Another tender of the same buyer, read, with one experience term."""
    keys = {part: uuid.uuid4() for part in ("process", "notice", "document")}
    ids.setdefault("extra", []).append(keys)
    page = f"Τεχνική ικανότητα: {requirement}"
    reading = {"requirements": [_item("EXPERIENCE", "TECHNICAL", requirement, requirement,
                                      threshold=f"≥ {amount} €", document=keys["document"])]}
    params = dict(keys, tenant=ids["tenant"], buyer=ids["buyer"], source=ids["source"], name=name,
                  token=ids["tenant"].hex[:10] + name, page=page, reading=json.dumps(reading, ensure_ascii=False),
                  now=datetime.now(timezone.utc), deadline=datetime.now(timezone.utc) + timedelta(days=30))
    async with engine.begin() as conn:
        for statement in (
            "INSERT INTO procurement_processes (id, public_id, title, buyer_entity_id) "
            "VALUES (:process, :token, 'ERP ' || :name, :buyer)",
            "INSERT INTO procurement_acts (id, process_id, act_type, title, submission_date, publication_date, "
            "source_record_id, submission_deadline, amount_net) VALUES (:notice, :process, 'NOTICE', 'ERP ' || :name, "
            "CAST(:now AS date), CAST(:now AS date), :source, :deadline, 300000)",
            "INSERT INTO documents (id, act_id, source_record_id, document_type, object_uri, sha256, "
            "text_extraction_status, title) VALUES (:document, :notice, :source, 'KHMDHS_NOTICE_PDF', "
            "'test://' || :token, md5(:token) || md5('d' || :token), 'TEXT_LAYER', 'Διακήρυξη')",
            "INSERT INTO document_pages (document_id, page_number, text, extraction_method) "
            "VALUES (:document, 2, :page, 'TEXT_LAYER')",
            "INSERT INTO tender_requirement_readings (tenant_id, process_id, status, finished_at, pages_total, "
            "pages_read, model, result) VALUES (:tenant, :process, 'READ', :now, 2, 2, 'test-model', "
            "CAST(:reading AS jsonb))",
        ):
            await conn.execute(sa.text(statement), params)
    return keys["process"]


async def _drop_tenders(engine, ids):
    async with engine.begin() as conn:
        for keys in ids.get("extra", []):
            for statement in (
                "DELETE FROM fact_matches WHERE process_id = :process",
                "DELETE FROM tender_verdicts WHERE process_id = :process",
                "DELETE FROM tender_requirement_readings WHERE process_id = :process",
                "DELETE FROM document_pages WHERE document_id = :document",
                "DELETE FROM documents WHERE id = :document",
                "DELETE FROM procurement_acts WHERE id = :notice",
                "DELETE FROM process_members WHERE process_id = :process",
                "DELETE FROM procurement_processes WHERE id = :process",
            ):
                await conn.execute(sa.text(statement), keys)


async def _check(api, process, kind="EXPERIENCE"):
    reading = await api.get(f"/v1/requirement-readings/{process}")
    assert reading.status_code == 200, reading.text
    return next(item["check"] for item in reading.json()["requirements"] if item["kind"] == kind)


async def test_experience_terms_are_matched_once_and_reused_with_the_figures_checked_again(workspace):
    api, engine, ids, rescored = workspace
    done = (datetime.now(timezone.utc) - timedelta(days=100)).date().isoformat()
    project = (await api.post("/v1/company-facts", json=dict(
        category="REFERENCE", title="ERP για τον Δήμο Α", value="Οικονομική διαχείριση ΟΤΑ", amount_eur="150000",
        valid_from="2024-01-01", completed_on=done, role="ανάδοχος", public_client=True))).json()["seq"]
    turnover = (await api.post("/v1/company-facts", json=dict(
        category="TURNOVER", title="Κύκλος εργασιών 2020", value="Ισολογισμός", amount_eur="250000",
        period_year=2020, valid_from="2020-12-31"))).json()["seq"]
    # Years of experience belong to staff, a share to projects.
    assert (await api.post("/v1/company-facts", json=dict(
        category="REFERENCE", title="x", value="x", valid_from="2024-01-01", experience_years=5))).status_code == 422
    try:
        first = await _tender(engine, ids, "Α", ERP_TERM.format("100.000"), "100.000")
        second = await _tender(engine, ids, "Β", ERP_TERM.format("120.000"), "120.000")
        third = await _tender(engine, ids, "Γ", ERP_TERM.format("200.000"), "200.000")

        # Before an answer: open, with the project to pick.
        check = await _check(api, first)
        assert check["status"] == "UNREVIEWED" and check["candidates"] == [project] and check["term"]
        assert "ισχύει και σε άλλους διαγωνισμούς" in check["reason"]

        # The answer is checked against the tender and the register.
        registration = next(t for t in (await _checks(api, ids)).values() if t and t.get("kind") == "REGISTRATION")
        for body, status in (
            (dict(process_id=str(first), term="nope", facts=[project]), 404),
            (dict(process_id=str(ids["tender"]), term=registration["term"], facts=[project]), 422),
            (dict(process_id=str(first), term=check["term"], facts=[turnover]), 422),
            (dict(process_id=str(first), term=check["term"], facts=[project, 999999999]), 422),
        ):
            refused = await api.post("/v1/company-facts/matches", json=body)
            assert refused.status_code == status, (body, refused.text)

        await _stale_verdict(engine, dict(ids, tender=second))
        before = len(rescored)
        answered = await api.post("/v1/company-facts/matches",
                                  json=dict(process_id=str(first), term=check["term"], facts=[project]))
        assert answered.status_code == 201, answered.text
        match = answered.json()["seq"]
        assert len(rescored) == before + 1 and await _verdicts(engine, ids) == 0

        # The same term, and a later term in the same words with an amount the project passes.
        settled = await _check(api, first)
        assert (settled["status"], settled["by"], settled["facts"], settled["match"]) == ("MET", "FACTS", [project],
                                                                                          match)
        reused = await _check(api, second)
        assert (reused["status"], reused["match"]) == ("MET", match) and "Ίδιος όρος" in reused["reason"]
        # 200.000 € is more than the project's 150.000 €: open, with the project preselected.
        higher = await _check(api, third)
        assert higher["status"] == "UNREVIEWED" and "200.000 €" in higher["reason"]
        assert higher["preselected"] == [project]

        listed = (await api.get("/v1/company-facts/matches")).json()
        assert [(row["seq"], row["kind"], row["facts"]) for row in listed] == [(match, "EXPERIENCE", [project])]
        assert listed[0]["tender_title"] == "ERP Α" and "ERP" in listed[0]["requirement"]

        # Withdrawn: every tender is open again.
        assert (await api.post(f"/v1/company-facts/matches/{match}/retire")).status_code == 200
        assert (await api.post(f"/v1/company-facts/matches/{match}/retire")).status_code == 404
        assert (await _check(api, first))["status"] == (await _check(api, second))["status"] == "UNREVIEWED"
        assert (await api.get("/v1/company-facts/matches")).json() == []
        async with engine.connect() as conn:
            audited = dict((await conn.execute(sa.text(
                "SELECT action, count(*) FROM audit_log WHERE tenant_id = :tenant AND object_type = 'fact_match' "
                "GROUP BY action"), ids)).all())
        assert audited == {"fact_match.confirmed": 1, "fact_match.retired": 1}

        # Withdrawing the project leaves a confirmed answer on it open, with why.
        again = await api.post("/v1/company-facts/matches",
                               json=dict(process_id=str(first), term=check["term"], facts=[project]))
        assert again.status_code == 201
        assert (await api.post(f"/v1/company-facts/{project}/retire")).status_code == 200
        lapsed = await _check(api, first)
        assert lapsed["status"] == "UNREVIEWED" and f"#{project}" in lapsed["reason"]
    finally:
        await _drop_tenders(engine, ids)


async def test_matches_are_kept_per_workspace_and_never_rewritten(workspace):
    _, engine, ids, _ = workspace
    await _stale_verdict(engine, ids)
    insert = sa.text("""
        INSERT INTO fact_matches (tenant_id, company_afm, kind, subject, requirement, process_id, term_key, facts,
            confirmed_by)
        VALUES (:tenant, (SELECT company_afm FROM business_profiles WHERE tenant_id = :tenant), 'EXPERIENCE',
            ARRAY['ERP'], 'Ένα έργο ERP', :tender, 'k1', ARRAY[1]::bigint[], :user)
    """)
    async with engine.begin() as conn:
        await conn.execute(insert, ids)
    # An answer counts in every tender of the workspace.
    assert await _verdicts(engine, ids) == 0

    app_url = os.environ.get("PROCINTEL_APP_DATABASE_URL")
    if not app_url:
        pytest.skip("No app role URL")
    restricted = create_async_engine(app_url.replace("postgresql://", "postgresql+asyncpg://", 1))

    async def as_app(workspace_id, statement, params=None):
        async with restricted.begin() as conn:
            await conn.execute(sa.text("SELECT set_config('app.tenant_id', :id, true)"), {"id": str(workspace_id)})
            return await conn.execute(sa.text(statement), params or {})

    try:
        assert (await as_app(ids["tenant"], "SELECT count(*) FROM fact_matches")).scalar_one() == 1
        assert (await as_app(ids["other"], "SELECT count(*) FROM fact_matches")).scalar_one() == 0
        for statement in ("UPDATE fact_matches SET facts = ARRAY[2]::bigint[]", "UPDATE fact_matches SET subject = "
                          "ARRAY['X']", "DELETE FROM fact_matches", "TRUNCATE fact_matches"):
            with pytest.raises(sa.exc.DBAPIError):
                await as_app(ids["tenant"], statement)
        retired = await as_app(ids["tenant"], "UPDATE fact_matches SET status = 'RETIRED', retired_by = :user, "
                                              "retired_at = clock_timestamp()", {"user": ids["user"]})
        assert retired.rowcount == 1
        # The register's new columns: a share may be filled in when confirming, years of experience not changed.
        with pytest.raises(sa.exc.DBAPIError):
            await as_app(ids["tenant"], "UPDATE company_facts SET experience_years = 1")
    finally:
        await restricted.dispose()
