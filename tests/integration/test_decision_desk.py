import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api.main import app

URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="Requires isolated PostGIS")


@pytest.fixture
async def desk(monkeypatch):
    engine = create_async_engine(
        URL.replace("postgresql://", "postgresql+asyncpg://", 1)
    )
    tenant, process = uuid4(), uuid4()
    monkeypatch.setenv("PROCINTEL_DEV_AUTH", "true")
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(tenant))
    monkeypatch.setenv("PROCINTEL_DEV_EMAIL", f"{tenant}@example.test")
    async with engine.begin() as conn:
        for query in (
            "INSERT INTO tenants(id,name,plan) VALUES(:t,'Desk test','PROFESSIONAL')",
            "INSERT INTO business_profiles(id,tenant_id,company_afm) VALUES(gen_random_uuid(),:t,'123456789')",
            "INSERT INTO procurement_processes(id,public_id,title) VALUES(:p,:name,'Fixture')",
        ):
            await conn.execute(
                sa.text(query), dict(t=tenant, p=process, name=str(process))
            )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(f"/v1/bids/{process}")
            assert response.status_code == 201, response.text
            yield client, f"/v1/decisions/{process}", engine, tenant, process
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                sa.text("DELETE FROM bid_workspaces WHERE tenant_id=:t"), {"t": tenant}
            )
            await conn.execute(
                sa.text(
                    "DELETE FROM act_parties WHERE act_id IN (SELECT id FROM procurement_acts WHERE process_id=:p)"
                ),
                dict(p=process),
            )
            await conn.execute(
                sa.text("DELETE FROM procurement_acts WHERE process_id=:p"),
                {"p": process},
            )
            await conn.execute(
                sa.text("DELETE FROM procurement_processes WHERE id=:p"), {"p": process}
            )
        await engine.dispose()


async def test_submission_and_outcome(desk):
    client, url, engine, tenant, process = desk
    yesterday = datetime.now(timezone.utc) - timedelta(days=1)
    bid = dict(
        kind="SUBMISSION",
        submitted_at=yesterday.isoformat(),
        source="receipt 11",
        price_net="120.50",
        prep_cost=10,
        hours=2,
        rationale="good match",
        lot="3",
    )
    result = dict(
        kind="OUTCOME",
        decided_at=datetime.now(timezone.utc).isoformat(),
        result="REJECTED",
        reason="certificate expired",
        source="notice 77",
        lot="3",
    )
    for data, code in [
        (result, 409),
        (bid, 201),
        (bid, 409),
        (result, 201),
        (result, 409),
    ]:
        response = await client.post(url, json=data)
        assert response.status_code == code, response.text
    data = (await client.get(url)).json()
    assert data["lots"] == ["3"] and data["entries"] == []
    assert data["portfolio"] == dict(
        submitted=1, resolved=1, won=0, rejected=1, win_pct=0, profit_per_hour=-5
    )
    assert (await client.get(url + "?lot=3")).json()["entries"][1]["payload"][
        "reason"
    ] == result["reason"]
    async with engine.begin() as conn:
        await conn.execute(
            sa.text(
                "UPDATE business_profiles SET company_afm='012345678' WHERE tenant_id=:t"
            ),
            {"t": tenant},
        )
    assert (await client.get(url + "?lot=3")).json()["portfolio"]["submitted"] == 0


async def test_mandatory_evidence(desk):
    client, url, _, _, process = desk
    response = await client.post(
        f"/v1/bids/{process}/requirements",
        json={
            "title": "ISO 9001",
            "requirement_type": "CERTIFICATE",
            "mandatory": True,
            "status": "MET",
        },
    )
    assert response.status_code == 201, response.text
    term = (await client.get(url)).json()["terms"][0]
    assert term["status"] == "UNREVIEWED"
    review = dict(
        kind="REVIEW",
        term=term["term"],
        source="p. 7",
        status="MET",
        rationale="matches",
    )
    assert (await client.post(url, json=review)).status_code == 409
    cap = dict(
        kind="CAPABILITY",
        category="CERTIFICATE",
        title="ISO 9001",
        value="certified",
        source="audit",
        valid_from="2020-01-01",
    )
    response = await client.post(url, json=cap)
    assert response.status_code == 201, response.text
    assert (
        await client.post(url, json=dict(review, proof=response.json()["seq"]))
    ).status_code == 201
    assert (await client.get(url)).json()["terms"][0]["status"] == "MET"
    assert (await client.get(url + "?lot=4")).json()["terms"][0][
        "status"
    ] == "UNREVIEWED"
    await client.post(url, json=dict(cap, expires="2020-03-01"))
    assert (await client.get(url)).json()["terms"][0]["expired"]


async def test_dated_network(desk):
    client, url, engine, _, _ = desk
    company = uuid4()
    async with engine.begin() as conn:
        await conn.execute(
            sa.text("""INSERT INTO entities(id,canonical_name,normalized_name,entity_type)
                                      VALUES(:id,'Sample','sample','COMPANY')"""),
            {"id": company},
        )
    link = dict(
        kind="LINK",
        subject_id="person:123",
        subject="Example",
        state="DOCUMENTED",
        source="official record",
        start="2024-01-01",
        end="2025-01-01",
        relation="SIGNS",
    )
    assert (await client.post(url, json=link)).status_code == 201
    control = dict(link, relation="CONTROLS", company=str(company))
    assert (await client.post(url, json=control)).status_code == 201
    data = (await client.get(url + "/network?at=2024-05-01")).json()
    assert data["connections"][0]["companies"] == [str(company)]
    assert not (await client.get(url + "/network?at=2026-01-01")).json()["connections"]
    await client.post(url, json=dict(control, state="RETRACTED"))
    assert not (await client.get(url + "/network?at=2024-05-01")).json()["connections"]


async def test_market_scope(desk):
    from services.analytics.bid_scenarios import market

    _, _, engine, tenant, process = desk
    async with engine.begin() as conn:
        await conn.execute(
            sa.text(
                "CREATE TEMP TABLE process_rollups ON COMMIT DROP AS SELECT * FROM public.process_rollups LIMIT 0"
            )
        )
        await conn.execute(
            sa.text("""INSERT INTO process_rollups(process_id,cpv_prefix_4,nuts_code,notice_published_on)
                                    VALUES (:id,'1234','EL3',CURRENT_DATE)"""),
            {"id": process},
        )
        response = await market(
            conn, dict(tenant=tenant, process=process, afm="123456789")
        )
        assert response["available"] and response["prices"]["discounts"] is None
        assert response["field"]["pairs"] == []


async def test_event_comparison(desk):
    from services.analytics.event_windows import Event, timeline

    _, _, engine, tenant, process = desk
    async with engine.begin() as conn:
        company, buyer, peer = uuid4(), uuid4(), uuid4()
        await conn.execute(
            sa.text(
                "CREATE TEMP TABLE process_rollups ON COMMIT DROP AS SELECT * FROM public.process_rollups LIMIT 0"
            )
        )
        await conn.execute(
            sa.text("""INSERT INTO process_rollups(process_id,cpv_prefix_4,nuts_code,buyer_entity_id,
            procedure_type,first_award_on,allocated_supplier_ids,allocated_values_net,valued_total_net,supplier_count,cancelled)
            SELECT CASE WHEN i=1 THEN :p ELSE gen_random_uuid() END,'1234','EL3',
                   CASE WHEN i<=20 THEN CAST(:buyer AS uuid) ELSE CAST(:peer AS uuid) END,'OPEN',
                   CASE WHEN i%20 BETWEEN 1 AND 10 THEN DATE '2023-06-01' ELSE DATE '2024-06-01' END,
                   ARRAY[CAST(:company AS uuid)], ARRAY[CASE WHEN i BETWEEN 11 AND 20 THEN 80 ELSE 50 END],
                   100,1,false FROM generate_series(1,40) i"""),
            dict(p=process, buyer=buyer, peer=peer, company=company),
        )
        ev = Event(
            kind="EVENT",
            title="Example",
            source="Minutes",
            company=company,
            category="APPOINTMENT",
            occurred="2024-01-01",
        )
        result = await timeline(conn, dict(process=process), ev)
        assert result["matched_change_pp"] == result["relative_change_pp"] == 30
        assert result["windows"][1]["supplier_net"] == 800


async def test_preflight_checks_revision_and_rejects_missing_announcements(desk):
    client, url, *_ = desk
    report = (await client.get(url + "/preflight")).json()
    assert not report["ready"] and report["blockers"]
    control = dict(
        kind="CONTROL",
        check="PRICE",
        status="BLOCKED",
        revision=report["revision"],
        note="pending",
        source="p.7",
    )
    assert (await client.post(url, json=control)).status_code == 201
    assert (
        await client.post(url, json=dict(control, revision="a" * 64))
    ).status_code == 409
    assert (
        await client.get(url + "/review.zip?revision=" + report["revision"])
    ).status_code == 409


async def test_real_package_flow_and_invalidation(desk):
    from services.product.submission import REQUIRED
    from io import BytesIO
    from zipfile import ZipFile
    from packages.domain.tables import source_records, procurement_acts

    client, url, engine, tenant, process = desk
    source = uuid4()
    now = datetime.now(timezone.utc)
    async with engine.begin() as conn:
        await conn.execute(
            source_records.insert().values(
                id=source,
                source_system="KHMDHS",
                resource_type="DECISION",
                source_native_id=str(source),
                content_sha256=source.hex * 2,
                payload_uri=f"test://{source}",
                fetched_at=now,
                license_code="TEST",
                attribution_text="Decision fixture",
                parse_status="PARSED",
            )
        )
        await conn.execute(
            procurement_acts.insert().values(
                id=uuid4(),
                process_id=process,
                act_type="NOTICE",
                title="Fixture",
                publication_date=now.date(),
                submission_deadline=now + timedelta(days=30),
                source_record_id=source,
                amount_net=100,
            )
        )
    await client.patch(f"/v1/bids/{process}", json={"decision": "BID"})
    requirement = (
        await client.post(
            f"/v1/bids/{process}/requirements",
            json=dict(title="Documentation", mandatory=True, source_excerpt="Clause 1"),
        )
    ).json()
    data = (await client.get(url)).json()
    proof = (
        await client.post(
            url,
            json=dict(
                kind="CAPABILITY",
                category="REFERENCE",
                title="Project",
                value="delivered",
                source="certificate",
                valid_from="2022-01-01",
            ),
        )
    ).json()["seq"]
    review = await client.post(
        url,
        json=dict(
            kind="REVIEW",
            term=data["terms"][0]["term"],
            status="MET",
            proof=proof,
            rationale="Checked",
            source="p.7",
        ),
    )
    assert review.status_code == 201
    scenario = await client.post(
        url,
        json=dict(
            kind="SCENARIO",
            budget_net=100,
            offer_net=90,
            prep_cost=3,
            delivery_cost=55,
            partner_cost=0,
            source="Quote",
            formula="PRICE_ONLY",
        ),
    )
    assert scenario.status_code == 201, scenario.text
    assert (await client.get(url + "/assessment")).json()["eligible_terms"] == 1
    section = uuid4()
    async with engine.begin() as conn:
        await conn.execute(
            sa.text("""
            INSERT INTO proposal_sections(id,tenant_id,bid_workspace_id,section_key,title,status,
                                          body,requirement_id,citations,created_by)
            SELECT :section,:tenant,id,'a','Offer','APPROVED','Completed',:req,CAST(:citations AS jsonb),owner_user_id
            FROM bid_workspaces WHERE tenant_id=:tenant AND process_id=:process
        """),
            dict(
                section=section,
                tenant=tenant,
                process=process,
                req=requirement["id"],
                citations='[{"excerpt":"Clause 1"}]',
            ),
        )
    report = (await client.get(url + "/preflight")).json()
    assert report["blockers"] == [], report
    for check in REQUIRED:
        response = await client.post(
            url,
            json=dict(
                kind="CONTROL",
                check=check,
                checked_net=90 if check == "PRICE" else None,
                status="CONFIRMED",
                revision=report["revision"],
                note="ok",
                source="evidence",
            ),
        )
        assert response.status_code == 201
    download = url + "/review.zip?revision=" + report["revision"]
    response = await client.get(download)
    assert response.status_code == 200
    assert "proposal.docx" in ZipFile(BytesIO(response.content)).namelist()
    changed = await client.patch(
        f"/v1/proposals/sections/{section}", json={"body": "Revised answer."}
    )
    assert changed.json()["status"] == "IN_REVIEW"
    assert (await client.get(download)).status_code == 409


async def test_journal_isolation_and_cache_eviction(desk):
    client, url, engine, tenant, process = desk
    response = await client.post(
        url,
        json=dict(
            kind="CAPABILITY",
            category="CERTIFICATE",
            title="ISO",
            value="9001",
            source="certificate",
            valid_from="2022-01-01",
        ),
    )
    assert response.status_code == 201
    async with engine.begin() as conn:
        await conn.execute(
            sa.text("""INSERT INTO tender_verdicts(tenant_id,process_id,verdict,headline,decided_by,certainty)
            VALUES (:t,:p,'GO','fixture','GOOD_ODDS','HIGH')"""),
            dict(t=tenant, p=process),
        )
    response = await client.post(
        f"/v1/bids/{process}/requirements", json={"title": "New condition"}
    )
    assert response.status_code == 201
    async with engine.begin() as conn:
        assert not (
            await conn.execute(
                sa.text("SELECT 1 FROM tender_verdicts WHERE tenant_id=:t"),
                dict(t=tenant),
            )
        ).first()
    if not os.getenv("PROCINTEL_APP_DATABASE_URL"):
        pytest.skip("No app role URL")
    restricted = create_async_engine(
        os.environ["PROCINTEL_APP_DATABASE_URL"].replace(
            "postgresql://", "postgresql+asyncpg://", 1
        )
    )
    try:
        async with restricted.begin() as conn:
            for workspace, expected in [(tenant, 1), (uuid4(), 0)]:
                await conn.execute(
                    sa.text("SELECT set_config('app.tenant_id',:id,true)"),
                    dict(id=str(workspace)),
                )
                assert (
                    await conn.execute(
                        sa.text("SELECT count(*) FROM bid_journal WHERE process_id=:p"),
                        dict(p=process),
                    )
                ).scalar_one() == expected
    finally:
        await restricted.dispose()


async def test_journal_entries_are_never_changed_or_deleted(desk):
    client, url, engine, tenant, process = desk
    response = await client.post(
        url,
        json=dict(
            kind="CAPABILITY",
            category="CERTIFICATE",
            title="ISO",
            value="9001",
            source="certificate",
            valid_from="2022-01-01",
        ),
    )
    assert response.status_code == 201, response.text
    if not os.getenv("PROCINTEL_APP_DATABASE_URL"):
        pytest.skip("No app role URL")
    restricted = create_async_engine(
        os.environ["PROCINTEL_APP_DATABASE_URL"].replace(
            "postgresql://", "postgresql+asyncpg://", 1
        )
    )
    scope = sa.text("SELECT set_config('app.tenant_id',:id,true)")
    try:
        # A correction is a new entry: the app can still add one.
        async with restricted.begin() as conn:
            await conn.execute(scope, dict(id=str(tenant)))
            actor = (
                await conn.execute(
                    sa.text("SELECT actor_id FROM bid_journal WHERE process_id=:p"),
                    dict(p=process),
                )
            ).scalar_one()
            await conn.execute(
                sa.text("""INSERT INTO bid_journal(tenant_id,company_afm,process_id,lot,actor_id,kind,payload)
                VALUES (:t,'123456789',:p,'ALL',:a,'EVENT',CAST('{}' AS jsonb))"""),
                dict(t=tenant, p=process, a=actor),
            )
        for statement in (
            "UPDATE bid_journal SET payload = CAST('{}' AS jsonb)",
            "UPDATE bid_journal SET kind = 'EVENT'",
            "DELETE FROM bid_journal",
            "TRUNCATE bid_journal",
        ):
            with pytest.raises(sa.exc.DBAPIError):
                async with restricted.begin() as conn:
                    await conn.execute(scope, dict(id=str(tenant)))
                    await conn.execute(sa.text(statement))
        # Removing the workspace still removes its entries.
        async with restricted.begin() as conn:
            await conn.execute(scope, dict(id=str(tenant)))
            await conn.execute(
                sa.text("DELETE FROM bid_workspaces WHERE tenant_id=:t AND process_id=:p"),
                dict(t=tenant, p=process),
            )
    finally:
        await restricted.dispose()
    async with engine.connect() as conn:
        assert (
            await conn.execute(
                sa.text("SELECT count(*) FROM bid_journal WHERE process_id=:p"),
                dict(p=process),
            )
        ).scalar_one() == 0


async def test_frozen_abstention_import_and_correction(desk):
    client, url, *_ = desk
    result = await client.post(
        url,
        json=dict(
            kind="PURSUIT", choice="ABSTAIN", rationale="no proof", source="minutes"
        ),
    )
    assert result.status_code == 201, result.text
    now = datetime.now(timezone.utc)
    bid = dict(
        kind="SUBMISSION",
        submitted_at=(now - timedelta(days=2)).isoformat(),
        source="CRM-2",
        price_net=800,
        hours=10,
        prep_cost=100,
        rationale="test",
    )
    outcome = dict(
        kind="OUTCOME",
        decided_at=now.isoformat(),
        result="LOST",
        reason="price",
        source="CRM-3",
    )
    invalid = await client.post(url + "/history", json=[bid, bid])
    assert invalid.status_code == 409
    assert (await client.get(url)).json()["portfolio"]["submitted"] == 0
    imported = await client.post(url + "/history", json=[bid, outcome])
    assert imported.status_code == 201, imported.text
    correction = dict(
        kind="CORRECTION",
        replaces=imported.json()["inserted"][1],
        source="decision",
        rationale="new minutes",
        replacement=dict(outcome, result="WON", realised_profit=600),
    )
    assert (await client.post(url, json=correction)).status_code == 201
    assert (await client.post(url, json=correction)).status_code == 409
    data = (await client.get(url)).json()
    assert data["portfolio"]["profit_per_hour"] == 50
    assert data["routes"][0]["abstained"] == 1
    assert data["entries"][2]["payload"]["result"] == "LOST"
    assert data["entries"][0]["payload"]["assessment"]["action"]


async def test_separate_lots_and_revision(desk):
    from packages.domain.tables import source_records, procurement_acts

    client, url, engine, tenant, process = desk
    now = datetime.now(timezone.utc)
    src, notice, award, section = uuid4(), uuid4(), uuid4(), uuid4()
    async with engine.begin() as c:
        await c.execute(
            source_records.insert().values(
                id=src,
                source_system="KHMDHS",
                resource_type="NOTICE",
                source_native_id=str(src),
                content_sha256=src.hex * 2,
                payload_uri="test://fixture",
                fetched_at=now,
                license_code="TEST",
                attribution_text="fixture",
                parse_status="PARSED",
            )
        )
        for act, kind in [(notice, "NOTICE"), (award, "AWARD")]:
            await c.execute(
                procurement_acts.insert().values(
                    id=act,
                    process_id=process,
                    act_type=kind,
                    title="Fixture",
                    publication_date=now.date(),
                    submission_deadline=now + timedelta(days=14)
                    if act == notice
                    else None,
                    source_record_id=src,
                )
            )
            for lot in ["1", "2"] if act == notice else ["1"]:
                await c.execute(
                    sa.text(
                        "INSERT INTO procurement_lots(act_id,process_id,source_lot_id) VALUES(:a,:p,:lot)"
                    ),
                    dict(p=process, a=act, lot=lot),
                )
        await c.execute(
            sa.text("""INSERT INTO proposal_sections(id,tenant_id,bid_workspace_id,section_key,title,status,
                                          body,created_by)
            SELECT :section,:tenant,id,'a','Offer','APPROVED','Completed',owner_user_id
            FROM bid_workspaces WHERE tenant_id=:tenant AND process_id=:process"""),
            dict(tenant=tenant, section=section, process=process),
        )
        company = uuid4()
        await c.execute(
            sa.text("""INSERT INTO entities(id,entity_type,canonical_name,normalized_name)
                     VALUES (:id,'COMPANY','Fixture lotted','fixture lotted')"""),
            dict(id=company),
        )
        await c.execute(
            sa.text("""INSERT INTO act_parties(act_id,entity_id,party_role,lot_id)
              SELECT :act,:company,'SUPPLIER',id FROM procurement_lots WHERE act_id=:act"""),
            dict(act=award, company=company),
        )
    awarded = (await client.get(url + "?lot=1")).json()
    assert awarded["official"]["closed"] and awarded["awards"][0]["entity_id"] == str(
        company
    )
    link = dict(
        kind="LINK",
        subject_id="person:123",
        subject="Test",
        relation="CONTROLS",
        company=str(company),
        start="2020-01-01",
        state="DOCUMENTED",
        source="Register",
    )
    assert (await client.post(url, json=link)).status_code == 201
    result = (await client.get(url + "/network")).json()
    edge = next(e for e in result["edges"] if e["role"] == "AWARDED")
    assert edge["act"] == str(award) and edge["lot"] == "1"
    assert result["findings"][0]["cases"] == 1
    assert (
        await client.post(url, json=dict(link, state="RETRACTED"))
    ).status_code == 201
    assert not (await client.get(url + "/network")).json()["findings"]
    data = (await client.get(url + "?lot=2")).json()
    assert (
        not data["official"]["closed"]
        and not data["official"]["issues"]
        and not data["awards"]
    )
    assert data["official"]["lots"] == ["1", "2"]
    binding = dict(
        kind="BINDING",
        lot="2",
        target=str(section),
        status="INCLUDE",
        note="lot 2",
        source="annex",
    )
    assert (await client.post(url, json=dict(binding, lot="3"))).status_code == 409
    assert (await client.post(url, json=binding)).status_code == 201

    async def report(lot):
        return (await client.get(url + "/preflight?lot=" + lot)).json()["manifest"]

    assert (await report("2"))["sections"][0]["id"] == str(section)
    assert not (await report("1"))["sections"]
    assert (await client.get(f"/v1/bid-reports/{process}/verdict?lot=2")).json()[
        "decided_by"
    ] != "AWARDED"
    async with engine.begin() as c:
        await c.execute(
            sa.text(
                "UPDATE procurement_acts SET submission_deadline=now()+interval '2 days' WHERE id=:id"
            ),
            dict(id=notice),
        )
    assert not (await report("2"))["sections"]


async def test_real_followup_and_select_earlier_scenario(desk):
    client, url, _, _, process = desk
    info = (await client.get(url + "/assessment")).json()
    task = dict(
        lot="ALL",
        step=info["steps"][0],
        due_at=(datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
    )
    created = await client.post(url + "/follow-up", json=task)
    assert created.status_code == 201, created.text
    assert created.json()["assigned_user_id"]
    assert (await client.post(url + "/follow-up", json=task)).status_code == 409
    draft = await client.post(f"/v1/proposals/process/{process}/generate", json={})
    assert draft.status_code == 409
    scenario = dict(
        kind="SCENARIO",
        formula="PRICE_ONLY",
        offer_net=90,
        budget_net=100,
        delivery_cost=60,
        partner_cost=0,
        prep_cost=3,
        source="Offer",
    )
    option = (await client.post(url, json=scenario)).json()["seq"]
    assert (
        await client.post(url, json=dict(scenario, offer_net=95))
    ).status_code == 201
    choice = await client.post(
        url,
        json=dict(
            kind="PURSUIT",
            scenario=option,
            choice="BID",
            rationale="competitive",
            source="meeting",
        ),
    )
    assert choice.status_code == 201, choice.text
    journal = (await client.get(url)).json()["entries"]
    assert journal[-2]["payload"]["offer_net"] == "90"
    assert journal[-1]["payload"]["selected_copy"] == journal[-2]["seq"]


async def test_reject_irrelevant_proof_on_write_and_check_access(desk):
    client, url, _, _, process = desk
    await client.post(
        f"/v1/bids/{process}/requirements",
        json=dict(title="Turnover €1M", requirement_type="FINANCIAL", mandatory=True),
    )
    term = (await client.get(url)).json()["terms"][0]
    assert term["matching"]["categories"] == ["TURNOVER"]
    entry = dict(
        kind="CAPABILITY",
        category="STAFF",
        valid_from="2022-01-01",
        title="Staff",
        value="manager",
        source="CV",
    )
    proof = (await client.post(url, json=entry)).json()["seq"]
    review = dict(
        kind="REVIEW",
        term=term["term"],
        proof=proof,
        status="MET",
        minimum_eur=1000000,
        through_year=2025,
        rationale="test",
        source="clause",
    )
    assert (await client.post(url, json=review)).status_code == 409
    turnover = dict(
        entry,
        title="Accounts",
        category="TURNOVER",
        amount_eur=1200000,
        period_year=2025,
        value="certified",
        source="audit",
    )
    actual = (await client.post(url, json=turnover)).json()["seq"]
    assert (await client.post(url, json=dict(review, proof=actual))).status_code == 201
    assert (await client.get(url)).json()["terms"][0]["status"] == "MET"
    assert (
        await client.post(
            url,
            json=dict(
                kind="ACCESS", check="INVITATION", status="CONFIRMED", source="letter"
            ),
        )
    ).status_code == 201


async def test_network_research_without_bid_and_private_identity_lookup(desk):
    client, url, engine, tenant, process = desk
    person = f"person:{uuid4()}"
    evidence = dict(
        kind="LINK",
        subject_id=person,
        subject="Unique Person",
        relation="PUBLIC_OFFICE",
        state="CANDIDATE",
        source="Test record",
        start="2024-01-01",
    )
    saved = await client.post(url, json=evidence)
    assert saved.status_code == 201, saved.text
    identities = await client.get(
        url + "/people", params={"q": "Unique Person", "people": True}
    )
    assert identities.status_code == 200 and identities.json()[0]["id"] == person
    result = (await client.get(url + "/network")).json()
    assert any(
        edge["origin"] == person and edge["state"] == "CANDIDATE"
        for edge in result["edges"]
    )
    assert not result["connections"] and not result["repeated_roles"]
    buyer, other = uuid4(), uuid4()
    async with engine.begin() as conn:
        await conn.execute(
            sa.text("""
            INSERT INTO entities(id, canonical_name, normalized_name, entity_type)
            VALUES(:id, 'UX fixture', 'ux fixture', 'PUBLIC_BODY')
        """),
            dict(id=buyer),
        )
        await conn.execute(
            sa.text("""
            INSERT INTO procurement_processes(id, public_id, title, buyer_entity_id)
            VALUES(:p, :public, 'No workspace', :buyer)
        """),
            dict(p=other, public=str(other), buyer=buyer),
        )
    try:
        by_process = await client.get(f"/v1/decisions/{other}/network")
        assert by_process.status_code == 200, by_process.text
        assert by_process.json()["root"] == str(other)
        assert not any(e["origin"] == person for e in by_process.json()["edges"])
        by_buyer = await client.get(f"/v1/decisions/buyers/{buyer}/network")
        assert by_buyer.status_code == 200, by_buyer.text
        assert by_buyer.json()["root"] == str(buyer)
        assert (await client.get(f"/v1/bids/{other}")).status_code == 404
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                sa.text("DELETE FROM procurement_processes WHERE id=:p"), dict(p=other)
            )
            await conn.execute(
                sa.text("DELETE FROM entities WHERE id=:b"), dict(b=buyer)
            )
