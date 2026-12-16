"""Web intelligence against a real Postgres: the store's idempotent writes,
the read model behind the bid signals (verified sites only, media before the
tender date) and the company page endpoint.

Every run creates its own companies, so the test can run again on the same
database."""

from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from packages.domain.tables import (
    act_parties,
    entities,
    entity_company_snapshots,
    entity_identifiers,
    procurement_acts,
    procurement_processes,
    source_records,
)
from services.analytics.web_presence import company_web_intel, load_web_presence
from services.web_intel import store
from services.web_intel.facts import CERTIFICATION, OFFICE, REFERENCE, WebFact
from services.web_intel.filings import Filing
from services.web_intel.media import FeedItem, MediaSource, Mention
from services.web_intel.website import SiteCrawl, WebsiteTarget

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")

AS_OF = date(2026, 5, 1)


def _engine():
    return create_async_engine(DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1))


async def _award(conn, *, buyer, supplier, day: date) -> None:
    process_id, act_id, source_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await conn.execute(source_records.insert().values(
        id=source_id, source_system="TEST", resource_type="contract", source_native_id=str(act_id),
        content_sha256=uuid.uuid4().hex, payload_uri=f"test://{act_id}",
        fetched_at=datetime.now(timezone.utc), parse_status="PARSED",
    ))
    await conn.execute(procurement_processes.insert().values(
        id=process_id, public_id=f"webintel-{process_id}", title="Web intel test", buyer_entity_id=buyer,
    ))
    await conn.execute(procurement_acts.insert().values(
        id=act_id, process_id=process_id, act_type="AWARD", source_record_id=source_id,
        submission_date=day, amount_net=Decimal("10000"),
    ))
    await conn.execute(act_parties.insert().values(
        id=uuid.uuid4(), act_id=act_id, entity_id=supplier, party_role="SUPPLIER", source_record_id=source_id,
    ))


async def _seed(conn) -> dict:
    """A buyer and three winners: ACME (3 wins, website declared in ΓΕΜΗ,
    ΑΦΜ and ΓΕΜΗ number), BETA (2 wins, only a corporate e-mail) and GAMMA
    (1 win, nothing to crawl)."""
    tag = uuid.uuid4().hex[:8]
    ids = {name: uuid.uuid4() for name in ("buyer", "acme", "beta", "gamma")}
    await conn.execute(entities.insert(), [
        {"id": ids["buyer"], "entity_type": "PUBLIC_BODY", "canonical_name": f"Δήμος Δοκιμής {tag}",
         "normalized_name": f"δημος δοκιμης {tag}"},
        {"id": ids["acme"], "entity_type": "COMPANY", "canonical_name": f"ΑΚΜΕ{tag} ΤΕΧΝΙΚΗ ΑΕ",
         "normalized_name": f"ακμε{tag} τεχνικη αε"},
        {"id": ids["beta"], "entity_type": "COMPANY", "canonical_name": f"ΒΗΤΑ{tag} ΙΚΕ",
         "normalized_name": f"βητα{tag} ικε"},
        {"id": ids["gamma"], "entity_type": "COMPANY", "canonical_name": f"ΓΑΜΜΑ{tag} ΕΠΕ",
         "normalized_name": f"γαμμα{tag} επε"},
    ])
    now = datetime.now(timezone.utc)
    await conn.execute(entity_company_snapshots.insert(), [
        {"id": uuid.uuid4(), "entity_id": ids["acme"], "official_name": f"ΑΚΜΕ{tag} ΤΕΧΝΙΚΗ ΑΕ",
         "website": f"www.acme{tag}.gr", "email": f"info@acme{tag}.gr", "observed_at": now, "valid_from": now},
        {"id": uuid.uuid4(), "entity_id": ids["beta"], "official_name": f"ΒΗΤΑ{tag} ΙΚΕ",
         "website": None, "email": f"office@beta{tag}.gr", "observed_at": now, "valid_from": now},
        {"id": uuid.uuid4(), "entity_id": ids["gamma"], "official_name": f"ΓΑΜΜΑ{tag} ΕΠΕ",
         "website": None, "email": f"gamma{tag}@gmail.com", "observed_at": now, "valid_from": now},
    ])
    gemi_number = f"9{uuid.uuid4().int % 10**11:011d}"
    afm = f"8{uuid.uuid4().int % 10**8:08d}"
    await conn.execute(entity_identifiers.insert(), [
        {"id": uuid.uuid4(), "entity_id": ids["acme"], "scheme": "AFM", "value_raw": afm, "value_normalized": afm},
        {"id": uuid.uuid4(), "entity_id": ids["acme"], "scheme": "GEMI", "value_raw": gemi_number,
         "value_normalized": gemi_number},
    ])
    for supplier, wins in (("acme", 3), ("beta", 2), ("gamma", 1)):
        for offset in range(wins):
            await _award(conn, buyer=ids["buyer"], supplier=ids[supplier], day=AS_OF - timedelta(days=30 * (offset + 1)))
    await conn.execute(sa.text("REFRESH MATERIALIZED VIEW process_rollups"))
    return {**ids, "tag": tag, "gemi": gemi_number, "afm": afm}


def _crawl(target: WebsiteTarget, facts: list[WebFact], *, status="OK", verification="AFM_ON_SITE") -> SiteCrawl:
    return SiteCrawl(target, status, target.url if status == "OK" else None, verification,
                     pages=[object(), object()] if status == "OK" else [], facts=facts)  # type: ignore[list-item]


async def test_website_targets_and_site_facts_round_trip():
    engine = _engine()
    try:
        async with engine.begin() as conn:
            ids = await _seed(conn)
            tag = ids["tag"]
            wanted = [ids["acme"], ids["beta"], ids["gamma"]]

            candidates = await store.website_targets(conn, limit=10, entity_ids=wanted)
            assert [c.entity_id for c in candidates] == [ids["acme"], ids["beta"]]  # most wins first; gamma has only a free mail
            assert [c.wins for c in candidates] == [3, 2]
            acme_target = candidates[0].targets[0]
            assert (acme_target.url, acme_target.discovered_from) == (f"https://www.acme{tag}.gr", "GEMI_WEBSITE")
            assert acme_target.afm == ids["afm"]
            assert len(candidates[0].targets) == 1  # the e-mail domain is the same site
            beta_target = candidates[1].targets[0]
            assert (beta_target.url, beta_target.discovered_from) == (f"https://beta{tag}.gr", "GEMI_EMAIL_DOMAIN")

            page = f"https://www.acme{tag}.gr/contact"
            facts = [
                WebFact(CERTIFICATION, "ISO 9001", "ISO 9001", page, "Πιστοποίηση ISO 9001:2015"),
                WebFact(OFFICE, "712 02", "71202", page, "Λ. Κνωσού 10, 712 02 Ηράκλειο",
                        postal_code="71202", nuts_code="EL431"),
                WebFact(REFERENCE, f"Δήμος Δοκιμής {tag}", f"δημος δοκιμης {tag}", page, "Πελάτες μας",
                        related_entity_id=ids["buyer"]),
            ]
            assert await store.save_site(conn, _crawl(acme_target, facts)) == 3
            # read again within the refresh window: no longer a target
            again = await store.website_targets(conn, limit=10, entity_ids=wanted)
            assert [c.entity_id for c in again] == [ids["beta"]]

            # the next crawl no longer lists the office: it stops being current, nothing is duplicated
            assert await store.save_site(conn, _crawl(acme_target, [facts[0], facts[2]])) == 2
            rows = (await conn.execute(sa.text(
                "SELECT fact_type, is_current FROM company_web_facts WHERE entity_id = :id ORDER BY fact_type"
            ), {"id": ids["acme"]})).all()
            assert [(r.fact_type, r.is_current) for r in rows] == [
                ("CERTIFICATION", True), ("OFFICE", False), ("REFERENCE", True)]

            # an unreachable site records the outcome and no facts
            assert await store.save_site(conn, SiteCrawl(beta_target, "UNREACHABLE", error="ConnectTimeout")) == 0
            site = (await conn.execute(sa.text(
                "SELECT status, verification, pages_crawled, last_error FROM company_websites WHERE entity_id = :id"
            ), {"id": ids["beta"]})).one()
            assert tuple(site) == ("UNREACHABLE", "UNVERIFIED", 0, "ConnectTimeout")

            # a manually entered address replaces what ΓΕΜΗ suggests once it is due again
            await conn.execute(sa.text(
                """UPDATE company_websites SET discovered_from = 'MANUAL', url = 'https://manual.example.gr',
                   last_crawled_at = now() - interval '40 days' WHERE entity_id = :id"""
            ), {"id": ids["beta"]})
            manual = await store.website_targets(conn, limit=10, entity_ids=[ids["beta"]])
            assert [(t.url, t.discovered_from) for t in manual[0].targets] == [("https://manual.example.gr", "MANUAL")]
            await conn.rollback()
    finally:
        await engine.dispose()


async def test_media_filings_and_the_read_models():
    engine = _engine()
    try:
        async with engine.begin() as conn:
            ids = await _seed(conn)
            tag = ids["tag"]
            acme, beta, gamma = ids["acme"], ids["beta"], ids["gamma"]

            # sites: ACME verified (ΑΦΜ on site), BETA read but not verified
            acme_site = WebsiteTarget(acme, f"https://www.acme{tag}.gr", "GEMI_WEBSITE", ids["afm"])
            beta_site = WebsiteTarget(beta, f"https://beta{tag}.gr", "GEMI_EMAIL_DOMAIN")
            await store.save_site(conn, _crawl(acme_site, [
                WebFact(CERTIFICATION, "ISO 9001", "ISO 9001", acme_site.url),
                WebFact(OFFICE, "712 02", "71202", acme_site.url, postal_code="71202", nuts_code="EL431"),
                WebFact(OFFICE, "105 64", "10564", acme_site.url, postal_code="10564", nuts_code="EL303"),
                WebFact(REFERENCE, "Δήμος", "δημος", acme_site.url, related_entity_id=ids["buyer"]),
            ]))
            await store.save_site(conn, _crawl(beta_site, [
                WebFact(CERTIFICATION, "ISO 14001", "ISO 14001", beta_site.url)], verification="UNVERIFIED"))

            # media: a regional publisher of EL43 and a national one
            regional = MediaSource(f"regional{tag}.gr", f"https://regional{tag}.gr/feed/", "EL43")
            national = MediaSource(f"national{tag}.gr", f"https://national{tag}.gr/feed/", "NATIONAL")

            def item(slug: str, published: date) -> FeedItem:
                return FeedItem(f"https://news{tag}.gr/{slug}", f"Τίτλος {slug}", "Περίληψη", "Κείμενο",
                                datetime(published.year, published.month, published.day, 9, tzinfo=timezone.utc))

            def mention(entity, confidence: float) -> Mention:
                return Mention(entity, f"ΑΚΜΕ{tag}", f"… η ΑΚΜΕ{tag} ανέλαβε …", confidence)

            stored = []
            for source, slug, published, category, confidence in (
                (regional, "award", date(2026, 3, 1), "AWARD", 0.9),
                (national, "appeal", date(2026, 4, 1), "DISPUTE", 0.95),
                (national, "later", date(2026, 6, 1), "PROJECT", 0.9),   # after the tender date
                (national, "weak", date(2026, 2, 1), "OTHER", 0.5),      # below the confidence floor
            ):
                article_id = await store.save_article(conn, source, item(slug, published), via="FEED")
                await store.save_mentions(conn, article_id, [(mention(acme, confidence), category)],
                                          region_nuts=source.region_nuts)
                stored.append(article_id)
            # the same article read again (by search, weaker match): one article, one mention, best confidence kept
            again = await store.save_article(conn, regional, item("award", date(2026, 3, 1)), via="SEARCH")
            assert again == stored[0]
            await store.save_mentions(conn, again, [(mention(acme, 0.75), "AWARD")], region_nuts="EL43")
            row = (await conn.execute(sa.text(
                "SELECT count(*) AS n, max(confidence) AS best FROM media_mentions WHERE article_id = :id"
            ), {"id": again})).one()
            assert (row.n, float(row.best)) == (1, 0.9)

            # searches are logged once per company and publisher
            for results in (5, 7):
                await store.log_search(conn, entity_id=acme, domain=national.domain, query=f"ΑΚΜΕ{tag}",
                                       results=results, mentions=1)
            assert (acme, national.domain) in await store.searched_recently(conn, refresh_days=30)
            assert (await conn.execute(sa.text(
                "SELECT results FROM media_searches WHERE entity_id = :id"), {"id": acme})).scalar_one() == 7

            # ΓΕΜΗ filings: ACME is due until it has filings; saving twice does not duplicate
            assert (acme, ids["gemi"]) in await store.filing_targets(conn, limit=100_000)
            filings = [
                Filing("R-2025", "FINANCIAL_STATEMENTS", 2025, "Ισολογισμός 2025", None, None, date(2026, 4, 10), None),
                Filing("R-2024", "FINANCIAL_STATEMENTS", 2024, "Ισολογισμός 2024", None, None, date(2025, 4, 10), None),
                Filing("R-BOARD", "BOARD", None, "Εκλογή ΔΣ", None, date(2026, 1, 5), date(2026, 1, 20),
                       "https://example.test/doc.pdf"),
            ]
            assert await store.save_filings(conn, acme, filings) == 3
            assert await store.save_filings(conn, acme, filings) == 3
            assert (await conn.execute(sa.text(
                "SELECT count(*) FROM company_filings WHERE entity_id = :id"), {"id": acme})).scalar_one() == 3
            assert acme not in {e for e, _ in await store.filing_targets(conn, limit=100_000)}
            assert acme in {e for e, _ in await store.filing_targets(conn, limit=100_000, refresh=True)}

            # the bid-signal read model: verified sites only, media before the tender date
            presence = await load_web_presence(conn, [acme, beta, gamma], nuts2="EL43", as_of=AS_OF)
            a = presence[acme]
            assert a.website == acme_site.url and a.website_verification == "AFM_ON_SITE"
            assert sorted(a.office_nuts) == ["EL303", "EL431"] and a.offices_in("EL43") == ["EL431"]
            assert a.certifications == ("ISO 9001",)
            assert a.references == (ids["buyer"],)
            assert (a.media_mentions, a.media_in_region, a.media_disputes) == (2, 1, 1)
            assert a.latest_media == date(2026, 4, 1)
            assert a.latest_financials_year == 2025
            b = presence[beta]
            assert b.website is None and b.certifications == ()  # read, but not shown to be BETA's
            assert presence[gamma].media_mentions == 0 and presence[gamma].website is None

            # the company page: everything current, newest media first, weak matches left out
            intel = await company_web_intel(conn, acme)
            assert intel.website["verified"] is True and intel.website["pages_crawled"] == 2
            assert set(intel.facts) == {"CERTIFICATION", "OFFICE", "REFERENCE"}
            assert intel.facts["REFERENCE"][0]["related_name"] == f"Δήμος Δοκιμής {tag}"
            assert [m["category"] for m in intel.media] == ["PROJECT", "DISPUTE", "AWARD"]
            assert intel.media_total == 3
            assert [f["reference"] for f in intel.filings] == ["R-2025", "R-BOARD", "R-2024"]
            assert intel.financial_years == [2025, 2024]
            beta_intel = await company_web_intel(conn, beta)
            assert beta_intel.website["verified"] is False
            await conn.rollback()
    finally:
        await engine.dispose()


async def test_company_web_intel_endpoint(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("PROCINTEL_DEV_AUTH", "true")
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(uuid.uuid4()))
    monkeypatch.setenv("PROCINTEL_DEV_EMAIL", f"webintel-{uuid.uuid4().hex}@example.test")
    engine = _engine()
    async with engine.begin() as conn:  # committed: the API reads through its own connection
        ids = await _seed(conn)
        target = WebsiteTarget(ids["acme"], f"https://www.acme{ids['tag']}.gr", "GEMI_WEBSITE", ids["afm"])
        await store.save_site(conn, _crawl(target, [
            WebFact(CERTIFICATION, "ISO 9001", "ISO 9001", target.url, "ISO 9001:2015")]))
    await engine.dispose()

    from apps.api.main import app

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/v1/companies/{ids['acme']}/web-intel")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["company_id"] == str(ids["acme"])
        assert body["website"]["verified"] is True and body["website"]["status"] == "OK"
        assert body["facts"]["CERTIFICATION"][0]["value"] == "ISO 9001"
        assert body["facts"]["CERTIFICATION"][0]["evidence_quote"] == "ISO 9001:2015"
        assert body["media"] == [] and body["media_total"] == 0 and body["filings"] == []

        empty = await client.get(f"/v1/companies/{ids['gamma']}/web-intel")
        assert empty.status_code == 200
        assert empty.json()["website"] is None and empty.json()["facts"] == {}

        assert (await client.get(f"/v1/companies/{uuid.uuid4()}/web-intel")).status_code == 404
        assert (await client.get("/v1/companies/not-a-uuid/web-intel")).status_code == 422


async def test_reclassify_filings_corrects_rows_stored_under_the_old_rules():
    engine = _engine()
    try:
        async with engine.begin() as conn:
            ids = await _seed(conn)
            label = "AE - (Αυτοματοποιημένη Καταχώριση) Ισολογισμός Χρήσης 2019 και μετά Με εκλογή ελεγκτών"
            await conn.execute(sa.text(
                """
                INSERT INTO company_filings (id, entity_id, source, reference, kind, fiscal_year, subject, summary,
                                             decided_on, registered_on)
                VALUES (gen_random_uuid(), :id, 'GEMI', 'OLD-1', 'FINANCIAL_STATEMENTS', 2019,
                        'Καταχώρηση απόφασης για την έγκριση οικονομικών καταστάσεων', :label, '2026-06-27', '2026-07-16'),
                       (gen_random_uuid(), :id, 'GEMI', 'OLD-2', 'FINANCIAL_STATEMENTS', 2019,
                        'Ανακοίνωση εκλογής ελεγκτών', :label, '2026-06-27', '2026-07-16')
                """
            ), {"id": ids["acme"], "label": label})

            counts = await store.reclassify_filings(conn)
            assert counts["kind_changed"] >= 1 and counts["year_changed"] >= 2 and counts["summary_dropped"] >= 1
            rows = {row.reference: row for row in await conn.execute(sa.text(
                "SELECT reference, kind, fiscal_year, summary FROM company_filings WHERE entity_id = :id"
            ), {"id": ids["acme"]})}
            assert (rows["OLD-1"].kind, rows["OLD-1"].fiscal_year, rows["OLD-1"].summary) == (
                "FINANCIAL_STATEMENTS", 2025, label)
            assert (rows["OLD-2"].kind, rows["OLD-2"].fiscal_year, rows["OLD-2"].summary) == ("OTHER", None, None)
            again = await store.reclassify_filings(conn)
            assert again["kind_changed"] == again["year_changed"] == again["summary_dropped"] == 0
            await conn.rollback()
    finally:
        await engine.dispose()


async def test_companies_with_only_free_mail_do_not_take_the_website_places():
    engine = _engine()
    try:
        async with engine.begin() as conn:
            ids = await _seed(conn)
            # DELTA wins most but has only a gmail address: it can never be crawled
            delta = uuid.uuid4()
            now = datetime.now(timezone.utc)
            await conn.execute(entities.insert().values(
                id=delta, entity_type="COMPANY", canonical_name=f"ΔΕΛΤΑ{ids['tag']} ΑΕ",
                normalized_name=f"δελτα{ids['tag']} αε"))
            await conn.execute(entity_company_snapshots.insert().values(
                id=uuid.uuid4(), entity_id=delta, email=f"delta{ids['tag']}@gmail.com", observed_at=now, valid_from=now))
            for offset in range(5):
                await _award(conn, buyer=ids["buyer"], supplier=delta, day=AS_OF - timedelta(days=10 + offset))
            await conn.execute(sa.text("REFRESH MATERIALIZED VIEW process_rollups"))

            chosen = await store.website_targets(conn, limit=1, entity_ids=[delta, ids["beta"], ids["gamma"]])
            assert [c.entity_id for c in chosen] == [ids["beta"]]
            await conn.rollback()
    finally:
        await engine.dispose()
