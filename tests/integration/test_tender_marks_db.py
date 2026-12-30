"""The owner's answers on a tender page and in the list, end to end: whether
the buyer asked for an offer, and bidding although the odds say Skip. Each
answer is kept, the page and the list change at once, the decision desk's
access review counts the same way, and another workspace sees nothing.

Skipped unless $DATABASE_URL points at an isolated test database.
"""

from __future__ import annotations

import os
import random
import uuid
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api.main import app
from services.analytics.bid_signals import COMPUTABLE, BidSignals, Signal
from services.product import tender_decision

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")

BAND = {"band": "10000-20000", "signed": 7000, "direct_pct": 90.7, "uninvited_pct": 52.0,
        "days_p25": 12, "days_median": 22, "days_p75": 40}
REASON = "Έχουμε το μόνο πιστοποιημένο προϊόν που ζητά ο φορέας"


def _signals(process_id, winnability: str) -> BidSignals:
    chance = {"OPEN": 48.0, "LOCKED": 3.0}[winnability]
    rows = [
        Signal("W-01", COMPUTABLE, "", 10, {"supplier_id": "alfa", "supplier_name": "ΑΛΦΑ ΑΕ", "streak": 1, "wins": 1}),
        Signal("W-03", COMPUTABLE, "", 40, {"newcomer_wins": 1, "newcomer_rate_pct": 35.0}),
    ]
    return BidSignals(
        process_id=str(process_id), as_of=date.today(), group="CPV 7200", period_from=date.today() - timedelta(days=900),
        group_size=40, winnability=winnability, winnability_reasons=["λόγος"], signals=rows, history_months=30,
        newcomer_chance_pct=chance, newcomer_chance_tenders=300,
    )


@pytest.fixture
async def workspace(monkeypatch):
    engine = create_async_engine(DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1))
    ids = {name: uuid.uuid4() for name in (
        "tenant", "other", "buyer", "source", "request", "request_act", "locked", "notice", "document",
    )}
    afm = "8" + "".join(random.choice("0123456789") for _ in range(8))
    other_afm = "7" + "".join(random.choice("0123456789") for _ in range(8))
    token = ids["tenant"].hex[:10]
    now = datetime.now(timezone.utc)
    monkeypatch.setenv("PROCINTEL_DEV_AUTH", "true")
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(ids["tenant"]))
    monkeypatch.setenv("PROCINTEL_DEV_EMAIL", f"{token}@example.test")
    # The odds and the direct-award numbers are measured elsewhere; here the
    # request is a direct award with open odds and the tender a closed market.
    monkeypatch.setattr(tender_decision, "likely_direct_award",
                        lambda amount: BAND if amount is not None and amount < 30000 else None)

    async def signals(conn, process_id, **_):
        return _signals(process_id, "LOCKED" if process_id == ids["locked"] else "OPEN")

    monkeypatch.setattr(tender_decision, "compute_bid_signals", signals)
    params = dict(ids, afm=afm, other_afm=other_afm, token=token, now=now, today=now.date(),
                  deadline=now + timedelta(days=30))
    statements = [
        "INSERT INTO tenants (id, name, plan) VALUES (:tenant, :token, 'PROFESSIONAL'), "
        "(:other, :token || '-other', 'PROFESSIONAL')",
        "INSERT INTO business_profiles (id, tenant_id, company_name, cpv_prefixes, keywords, nuts_codes, "
        "classification_version, company_afm) VALUES "
        "(gen_random_uuid(), :tenant, :token, ARRAY['72000000'], ARRAY[]::text[], ARRAY[]::text[], 1, :afm), "
        "(gen_random_uuid(), :other, :token || '-other', ARRAY['72000000'], ARRAY[]::text[], ARRAY[]::text[], 1, "
        ":other_afm)",
        "INSERT INTO entities (id, entity_type, canonical_name, normalized_name, country_code) VALUES "
        "(:buyer, 'PUBLIC_BODY', 'ΔΗΜΟΣ ' || :token, 'δημος ' || :token, 'GR')",
        "INSERT INTO source_records (id, source_system, resource_type, source_native_id, content_sha256, payload_uri, "
        "fetched_at, license_code, attribution_text, parse_status) VALUES (:source, 'KHMDHS', 'notice', :token, "
        "md5(:token) || md5(:token), 'test://' || :token, :now, 'TEST', 'Marks fixture', 'PARSED')",
        "INSERT INTO procurement_processes (id, public_id, title, buyer_entity_id) VALUES "
        "(:request, :token || '-request', 'Συντήρηση λογισμικού ' || :token, :buyer), "
        "(:locked, :token || '-locked', 'Πληροφοριακό σύστημα ' || :token, :buyer)",
        # A request for funds, not announced: small enough to be a direct award.
        "INSERT INTO procurement_acts (id, process_id, act_type, title, submission_date, publication_date, "
        "source_record_id, amount_net) VALUES (:request_act, :request, 'REQUEST', 'Συντήρηση λογισμικού ' || :token, "
        "CAST(:today AS date) - 3, CAST(:today AS date) - 3, :source, 15000)",
        "INSERT INTO procurement_acts (id, process_id, act_type, title, submission_date, publication_date, "
        "source_record_id, submission_deadline, amount_net) VALUES (:notice, :locked, 'NOTICE', "
        "'Πληροφοριακό σύστημα ' || :token, CAST(:today AS date), CAST(:today AS date), :source, :deadline, 200000)",
        "INSERT INTO act_cpv_codes (act_id, cpv_code, is_primary) VALUES (:request_act, '72000000', TRUE), "
        "(:notice, '72000000', TRUE)",
    ]
    async with engine.begin() as conn:
        for statement in statements:
            await conn.execute(sa.text(statement), params)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api:
            yield api, engine, ids, monkeypatch
    finally:
        async with engine.begin() as conn:
            for statement in (
                "DELETE FROM audit_log WHERE tenant_id IN (:tenant, :other)",
                "DELETE FROM tender_marks WHERE tenant_id IN (:tenant, :other)",
                "DELETE FROM tender_verdicts WHERE tenant_id IN (:tenant, :other)",
                "DELETE FROM bid_journal WHERE tenant_id IN (:tenant, :other)",
                "DELETE FROM bid_workspaces WHERE tenant_id IN (:tenant, :other)",
                "DELETE FROM documents WHERE id = :document",
                "DELETE FROM act_cpv_codes WHERE act_id IN (:request_act, :notice)",
                "DELETE FROM procurement_acts WHERE process_id IN (:request, :locked)",
                "DELETE FROM process_members WHERE process_id IN (:request, :locked)",
                "DELETE FROM procurement_processes WHERE id IN (:request, :locked)",
                "DELETE FROM entities WHERE id = :buyer",
                "DELETE FROM source_records WHERE id = :source",
            ):
                await conn.execute(sa.text(statement), ids)
        await engine.dispose()


async def _page(api, process):
    response = await api.get(f"/v1/bid-reports/{process}/verdict")
    assert response.status_code == 200, response.text
    return response.json()


async def _listed(api, process):
    response = await api.get("/v1/intelligence/opportunities", params={"process_id": str(process)})
    assert response.status_code == 200, response.text
    (row,) = response.json()
    return row


async def _invite(api, process, status):
    response = await api.post(f"/v1/tender-marks/{process}/invitation", json={"status": status})
    assert response.status_code == 200, response.text
    return response.json()


async def test_the_invitation_answer_changes_the_page_and_the_list_at_once(workspace):
    api, engine, ids, _ = workspace
    request = ids["request"]

    page = await _page(api, request)
    assert (page["verdict"], page["decided_by"]) == ("CHECK_INVITATION", "LIKELY_DIRECT_AWARD")
    assert page["asks_invitation"] and page["invitation"] is None
    assert page["marks"]["invitation"] is None and page["marks"]["override"] is None

    # Not invited: a Skip, on the page and in the list, with the answer kept.
    refused = await _invite(api, request, "REFUSED")
    assert (refused["verdict"], refused["decided_by"], refused["invitation"]) == ("SKIP", "NOT_INVITED", "REFUSED")
    assert refused["marks"]["invitation"] == "REFUSED" and refused["marks"]["invitation_current"]
    row = await _listed(api, request)
    assert (row["verdict"], row["asks_invitation"], row["invitation"]) == ("SKIP", True, "REFUSED")

    # Invited: no longer a question of the invitation; the deadline of the invitation is asked for.
    invited = await _invite(api, request, "CONFIRMED")
    assert invited["verdict"] != "CHECK_INVITATION" and invited["decided_by"] == "NO_DEADLINE"
    assert (await _listed(api, request))["invitation"] == "CONFIRMED"

    # "Not known yet" asks again.
    unknown = await _invite(api, request, "UNKNOWN")
    assert (unknown["verdict"], unknown["decided_by"]) == ("CHECK_INVITATION", "LIKELY_DIRECT_AWARD")

    async with engine.connect() as conn:
        kept = (await conn.execute(sa.text(
            "SELECT status FROM tender_marks WHERE tenant_id = :tenant AND kind = 'INVITATION' ORDER BY seq"
        ), ids)).scalars().all()
        logged = (await conn.execute(sa.text(
            "SELECT count(*) FROM audit_log WHERE tenant_id = :tenant AND action = 'tender_mark.invitation'"
        ), ids)).scalar_one()
    assert kept == ["REFUSED", "CONFIRMED", "UNKNOWN"] and logged == 3


async def test_the_desks_access_review_and_the_list_answer_count_alike_and_the_later_wins(workspace):
    api, engine, ids, _ = workspace
    request = ids["request"]
    assert (await api.post(f"/v1/bids/{request}")).status_code == 201
    await _invite(api, request, "CONFIRMED")
    desk = await api.post(f"/v1/decisions/{request}", json={
        "kind": "ACCESS", "check": "INVITATION", "status": "REFUSED", "source": "Τηλέφωνο με τον φορέα",
    })
    assert desk.status_code == 201, desk.text
    page = await _page(api, request)
    assert (page["decided_by"], page["invitation"]) == ("NOT_INVITED", "REFUSED")
    again = await _invite(api, request, "CONFIRMED")
    assert again["invitation"] == "CONFIRMED" and again["decided_by"] != "NOT_INVITED"

    # A new file on the request changes the notice: the answer no longer counts and is asked again.
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO documents (id, act_id, source_record_id, document_type, object_uri, sha256, "
            "text_extraction_status, title) VALUES (:document, :request_act, :source, 'KHMDHS_NOTICE_PDF', "
            "'test://' || gen_random_uuid()::text, md5(gen_random_uuid()::text) || md5('d'), 'TEXT_LAYER', 'Πρόσκληση')"
        ), ids)
    lapsed = await _page(api, request)
    assert lapsed["invitation"] is None and lapsed["decided_by"] == "LIKELY_DIRECT_AWARD"
    assert lapsed["marks"]["invitation"] == "CONFIRMED" and not lapsed["marks"]["invitation_current"]


async def test_a_skip_on_the_odds_is_set_aside_with_a_reason_and_withdrawn(workspace):
    api, engine, ids, _ = workspace
    locked = ids["locked"]
    page = await _page(api, locked)
    assert (page["verdict"], page["decided_by"], page["overridable"]) == ("SKIP", "CLOSED_TO_NEWCOMERS",
                                                                          "CLOSED_TO_NEWCOMERS")
    assert "όλες μαζί" in page["headline"]

    # Only a Skip on the odds can be set aside, and only with a reason.
    assert (await api.post(f"/v1/tender-marks/{ids['request']}/override", json={"reason": REASON})).status_code == 409
    assert (await api.post(f"/v1/tender-marks/{locked}/override", json={"reason": "γιατί"})).status_code == 422

    overridden = await api.post(f"/v1/tender-marks/{locked}/override", json={"reason": REASON})
    assert overridden.status_code == 200, overridden.text
    body = overridden.json()
    # Nobody read the terms yet: the readiness check decides now, not the odds.
    assert body["verdict"] == "CONSIDER" and body["decided_by"] == "REVIEW_REQUIREMENTS"
    assert body["marks"]["override"] == REASON and body["marks"]["override_rule"] == "CLOSED_TO_NEWCOMERS"
    assert (await _listed(api, locked))["verdict"] == "CONSIDER"

    # Its outcome is set against the odds it overrode, on the desk.
    assert (await api.post(f"/v1/bids/{locked}")).status_code == 201
    submitted = await api.post(f"/v1/decisions/{locked}", json={
        "kind": "SUBMISSION", "source": "ΕΣΗΔΗΣ", "submitted_at": (datetime.now(timezone.utc) - timedelta(hours=1))
        .isoformat(), "price_net": "150000", "prep_cost": "2000", "hours": 40, "rationale": REASON,
    })
    assert submitted.status_code == 201, submitted.text
    record = (await api.get(f"/v1/decisions/{locked}")).json()["against_the_odds"]
    assert (record["overrides"], record["submitted"]) == (1, 1)

    withdrawn = await api.post(f"/v1/tender-marks/{locked}/override/withdraw", json={})
    assert withdrawn.status_code == 200, withdrawn.text
    assert (withdrawn.json()["verdict"], withdrawn.json()["marks"]["override"]) == ("SKIP", None)
    assert (await _listed(api, locked))["verdict"] == "SKIP"
    assert (await api.post(f"/v1/tender-marks/{locked}/override/withdraw", json={})).status_code == 409
    assert (await api.get(f"/v1/decisions/{locked}")).json()["against_the_odds"]["overrides"] == 0


async def test_marks_are_kept_per_workspace_and_never_rewritten(workspace):
    api, engine, ids, monkeypatch = workspace
    await _invite(api, ids["request"], "REFUSED")
    assert (await api.post(f"/v1/tender-marks/{ids['locked']}/override", json={"reason": REASON})).status_code == 200

    # Another workspace sees neither answer.
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(ids["other"]))
    monkeypatch.setenv("PROCINTEL_DEV_EMAIL", f"{ids['other'].hex[:10]}@example.test")
    page = await _page(api, ids["request"])
    assert page["invitation"] is None and page["marks"]["invitation"] is None
    assert (await _page(api, ids["locked"]))["verdict"] == "SKIP"
    assert (await _listed(api, ids["request"]))["invitation"] is None

    app_url = os.environ.get("PROCINTEL_APP_DATABASE_URL")
    if not app_url:
        pytest.skip("No app role URL")
    restricted = create_async_engine(app_url.replace("postgresql://", "postgresql+asyncpg://", 1))

    async def as_app(workspace_id, statement):
        async with restricted.begin() as conn:
            await conn.execute(sa.text("SELECT set_config('app.tenant_id', :id, true)"), {"id": str(workspace_id)})
            return await conn.execute(sa.text(statement))

    try:
        assert (await as_app(ids["tenant"], "SELECT count(*) FROM tender_marks")).scalar_one() == 2
        assert (await as_app(ids["other"], "SELECT count(*) FROM tender_marks")).scalar_one() == 0
        for statement in ("UPDATE tender_marks SET status = 'CONFIRMED'", "UPDATE tender_marks SET reason = 'x'",
                          "DELETE FROM tender_marks", "TRUNCATE tender_marks"):
            with pytest.raises(sa.exc.DBAPIError):
                await as_app(ids["tenant"], statement)
    finally:
        await restricted.dispose()
