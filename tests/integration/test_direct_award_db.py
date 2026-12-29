"""Before the direct award: small requests in the field, while there is time to ask to be invited."""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api.main import app
from packages.domain.tables import (
    act_cpv_codes,
    act_locations,
    act_parties,
    entities,
    entity_identifiers,
    procurement_acts,
    procurement_processes,
    source_records,
)
from services.analytics import repeat_purchase
from services.analytics.direct_award import direct_award_watch_for_tenant
from services.analytics.opportunity_scoring import score_opportunities_for_tenant

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")

BAND = {"signed": 7849, "direct_pct": 90.5, "uninvited_pct": 11.5, "days_p25": 11, "days_median": 21,
        "days_p75": 38, "invite_days_median": 5, "new_supplier_pct_invited": 43.2, "new_supplier_pct_uninvited": 22.8}
CALIBRATION = {
    "requests": {"since": "2026-04-01", "until": "2026-06-30"},
    "bands": {
        "10000-20000": BAND,
        "60000-140000": {**BAND, "signed": 853, "direct_pct": 48.9},  # not a direct-award band
    },
}
REPEATS = {"overall": {"cases": 4585, "new_supplier_pct": 13.1, "same_supplier_pct": 51.3},
           "divisions": {"77": {"cases": 68, "new_supplier_pct": 10.0, "same_supplier_pct": 60.0}}}


def valid_afm(first_eight: str) -> str:
    total = sum(int(digit) * 2 ** (8 - index) for index, digit in enumerate(first_eight))
    return first_eight + str(total % 11 % 10)


async def test_small_requests_in_the_field_are_listed_until_invited_or_too_old(monkeypatch) -> None:
    engine = create_async_engine((DATABASE_URL or "").replace("postgresql://", "postgresql+asyncpg://", 1))
    tenant, source, buyer, other_buyer, supplier = (uuid.uuid4() for _ in range(5))
    repeat_buyer, rival, own = (uuid.uuid4() for _ in range(3))
    token = uuid.uuid4().hex[:10]
    afm = valid_afm(str(uuid.uuid4().int)[:8])
    today = datetime.now(timezone.utc).date()
    monkeypatch.setattr(repeat_purchase, "load_calibration", lambda: REPEATS)
    monkeypatch.setenv("PROCINTEL_DEV_AUTH", "true")
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(tenant))
    monkeypatch.setenv("PROCINTEL_DEV_EMAIL", f"{token}@example.test")

    names = ("due", "too big", "too old", "invited", "other field", "elsewhere", "tiny", "past 1", "past 2",
             # A call-off, a repeat of another company's contract and of the workspace's own.
             "ΣΥΜΦΩΝΙΑ ΠΛΑΙΣΙΟ 01/26 κοπή χόρτων", "Συντήρηση πρασίνου πάρκων", "earlier park",
             "Κοπή χόρτων νεκροταφείου", "earlier cemetery")
    repeat_names = {"Συντήρηση πρασίνου πάρκων", "earlier park", "Κοπή χόρτων νεκροταφείου", "earlier cemetery"}
    processes = {name: uuid.uuid4() for name in names}

    def act(name: str, act_type: str = "REQUEST", *, days_ago: int = 5, amount: str = "15000", **extra) -> dict:
        return {
            "id": uuid.uuid4(), "process_id": processes[name], "act_type": act_type, "title": f"{token} {name}",
            "submission_date": today - timedelta(days=days_ago), "publication_date": today - timedelta(days=days_ago),
            "amount_net": Decimal(amount), "amount_gross": Decimal(amount) * Decimal("1.24"),
            # One insert takes every row's columns from the first, so each row names them all.
            "source_record_id": source, "procedure_type": None, **extra,
        }

    acts = [
        act("due"),
        act("too big", amount="90000"),
        act("too old", days_ago=60),
        act("invited"),
        act("invited", "NOTICE", days_ago=1, procedure_type="Απευθείας ανάθεση"),
        act("other field"),
        act("elsewhere"),
        act("tiny", amount="1000"),
        # The buyer's direct awards in the same CPV group over the last year.
        act("past 1", "CONTRACT", days_ago=200, procedure_type="Απευθείας ανάθεση"),
        act("past 2", "CONTRACT", days_ago=90, procedure_type="Απευθείας ανάθεση"),
        act("ΣΥΜΦΩΝΙΑ ΠΛΑΙΣΙΟ 01/26 κοπή χόρτων"),
        act("Συντήρηση πρασίνου πάρκων"),
        act("earlier park", "CONTRACT", days_ago=300, procedure_type="Απευθείας ανάθεση",
            title=f"{token} Συντήρηση πρασίνου πάρκων"),
        act("Κοπή χόρτων νεκροταφείου"),
        act("earlier cemetery", "CONTRACT", days_ago=250, procedure_type="Απευθείας ανάθεση",
            title=f"{token} Κοπή χόρτων νεκροταφείου"),
    ]
    winner = {processes["earlier park"]: rival, processes["earlier cemetery"]: own}
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("INSERT INTO tenants (id, name, plan) VALUES (:id, :name, 'PROFESSIONAL')"),
                               {"id": tenant, "name": token})
            await conn.execute(sa.text(
                """
                INSERT INTO business_profiles (id, tenant_id, company_name, cpv_prefixes, keywords, nuts_codes,
                                               classification_version, company_afm)
                VALUES (gen_random_uuid(), :tenant, :name, ARRAY['77310000'], ARRAY[]::text[], ARRAY['EL30'], 1, :afm)
                """), {"tenant": tenant, "name": token, "afm": afm})
            await conn.execute(source_records.insert().values(
                id=source, source_system="KHMDHS", resource_type="DIRECT_AWARD", source_native_id=token,
                content_sha256=uuid.uuid4().hex * 2, payload_uri=f"test://{token}",
                fetched_at=datetime.now(timezone.utc), license_code="TEST", attribution_text="Direct-award fixture",
                parse_status="PARSED",
            ))
            await conn.execute(entities.insert(), [
                {"id": buyer, "entity_type": "PUBLIC_BODY", "canonical_name": f"ΔΗΜΟΣ {token}",
                 "normalized_name": f"δημος {token}"},
                {"id": other_buyer, "entity_type": "PUBLIC_BODY", "canonical_name": f"ΑΛΛΟΣ ΔΗΜΟΣ {token}",
                 "normalized_name": f"αλλος δημος {token}"},
                {"id": supplier, "entity_type": "COMPANY", "canonical_name": f"ΚΗΠΟΤΕΧΝΙΚΗ {token}",
                 "normalized_name": f"κηποτεχνικη {token}"},
                {"id": repeat_buyer, "entity_type": "PUBLIC_BODY", "canonical_name": f"ΤΡΙΤΟΣ ΔΗΜΟΣ {token}",
                 "normalized_name": f"τριτος δημος {token}"},
                {"id": rival, "entity_type": "COMPANY", "canonical_name": f"ΠΡΑΣΙΝΟ {token}",
                 "normalized_name": f"πρασινο {token}"},
                {"id": own, "entity_type": "COMPANY", "canonical_name": f"ΕΜΕΙΣ {token}",
                 "normalized_name": f"εμεις {token}"},
            ])
            await conn.execute(entity_identifiers.insert().values(
                id=uuid.uuid4(), entity_id=own, scheme="AFM", value_raw=afm, value_normalized=afm, country_code="GR",
            ))
            await conn.execute(procurement_processes.insert(), [
                {"id": process_id, "public_id": f"{token}-{index}", "title": f"{token} {name}",
                 "buyer_entity_id": other_buyer if name == "elsewhere" else repeat_buyer if name in repeat_names
                 else buyer}
                for index, (name, process_id) in enumerate(processes.items())
            ])
            await conn.execute(procurement_acts.insert(), acts)
            await conn.execute(act_parties.insert(), [
                *({"id": uuid.uuid4(), "act_id": row["id"], "entity_id": buyer, "party_role": "BUYER"}
                  for row in acts),
                *({"id": uuid.uuid4(), "act_id": row["id"], "entity_id": winner.get(row["process_id"], supplier),
                   "party_role": "SUPPLIER"}
                  for row in acts if row["act_type"] == "CONTRACT"),
            ])
            await conn.execute(act_cpv_codes.insert(), [
                {"act_id": row["id"], "is_primary": True,
                 "cpv_code": "30200000-1" if row["title"].endswith("other field") else "77310000-6"}
                for row in acts
            ])
            await conn.execute(act_locations.insert(), [
                {"id": uuid.uuid4(), "act_id": row["id"],
                 "nuts_code": "EL52" if row["title"].endswith("elsewhere") else "EL303"}
                for row in acts
            ])

        async with engine.connect() as conn:
            # The list starts from the radar's scored tenders, as in production.
            await score_opportunities_for_tenant(conn, tenant_id=tenant)
            await conn.commit()
            found = await direct_award_watch_for_tenant(conn, tenant_id=tenant, today=today, calibration=CALIBRATION)
        listed = [item.title.removeprefix(f"{token} ") for item in found if item.title.startswith(token)]
        # Its own renewal first, the open one, then the one that most likely stays with the earlier
        # supplier; the call-off is left out.
        assert listed == ["Κοπή χόρτων νεκροταφείου", "due", "Συντήρηση πρασίνου πάρκων"]
        titles = {item.title.removeprefix(f"{token} "): item for item in found if item.title.startswith(token)}
        park, cemetery = titles["Συντήρηση πρασίνου πάρκων"], titles["Κοπή χόρτων νεκροταφείου"]
        assert park.earlier_signed_on == today - timedelta(days=300)
        assert park.earlier_supplier_names == (f"ΠΡΑΣΙΝΟ {token}",) and not park.earlier_is_you
        assert (park.repeat_new_supplier_pct, park.repeat_scope, park.likely_current_supplier) == (10.0, "77", True)
        assert cemetery.earlier_is_you and not cemetery.likely_current_supplier
        assert cemetery.top_supplier_is_you and not titles["due"].top_supplier_is_you
        assert titles["due"].earlier_signed_on is None
        due = titles["due"]
        assert due.buyer_name == f"ΔΗΜΟΣ {token}" and due.amount == Decimal("15000")
        assert due.expected_from == today - timedelta(days=5) + timedelta(days=11)
        assert due.expected_to == today - timedelta(days=5) + timedelta(days=38)
        assert (due.direct_pct, due.uninvited_pct, due.invite_days, due.sample) == (90.5, 11.5, 5, 7849)
        assert (due.buyer_direct_awards, due.buyer_suppliers) == (2, 1)
        assert (due.top_supplier_name, due.top_supplier_awards) == (f"ΚΗΠΟΤΕΧΝΙΚΗ {token}", 2)
        assert (due.measured_since, due.measured_until) == ("2026-04-01", "2026-06-30")

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/v1/intelligence/direct-award-watch")
            assert response.status_code == 200, response.text
            rows = {row["title"].removeprefix(f"{token} "): row for row in response.json()
                    if row["title"].startswith(token)}
            assert set(rows) == {"due", "Συντήρηση πρασίνου πάρκων", "Κοπή χόρτων νεκροταφείου"}
            assert rows["Συντήρηση πρασίνου πάρκων"]["likely_current_supplier"] is True
            assert rows["Κοπή χόρτων νεκροταφείου"]["earlier_is_you"] is True

            async def decided(name: str) -> dict:
                found = await client.get(f"/v1/bid-reports/{processes[name]}/verdict")
                assert found.status_code == 200, found.text
                return found.json()

            assert (await decided("ΣΥΜΦΩΝΙΑ ΠΛΑΙΣΙΟ 01/26 κοπή χόρτων"))["decided_by"] == "FRAMEWORK_CALL_OFF"
            park_verdict = await decided("Συντήρηση πρασίνου πάρκων")
            assert (park_verdict["verdict"], park_verdict["decided_by"]) == ("CHECK_INVITATION", "CURRENT_SUPPLIER")
            assert f"ΠΡΑΣΙΝΟ {token}" in park_verdict["headline"]
            # The same buyer gave the workspace's company the cemetery contract.
            can_win = next(answer for answer in park_verdict["answers"] if answer["key"] == "can_win")
            assert "σας έχει δώσει 1 ανάθεση" in can_win["answer"], can_win
            assert (await decided("Κοπή χόρτων νεκροταφείου"))["decided_by"] == "YOUR_REPEAT"

            verdict = await client.get(f"/v1/bid-reports/{processes['due']}/verdict")
            assert verdict.status_code == 200, verdict.text
            body = verdict.json()
            assert body["decided_by"] == "LIKELY_DIRECT_AWARD", body["headline"]
            assert "να σας στείλει την πρόσκληση" in body["headline"]
            worth = next(answer for answer in body["answers"] if answer["key"] == "worth")
            assert "οικονομική προσφορά" in worth["answer"]

            # The cost and margin are kept when a save leaves them out and cleared by null.
            base = {"description": "Κλάδεμα και κοπή χόρτων", "cpv_prefixes": ["77310000"], "nuts_codes": ["EL30"],
                    "classify": False}
            saved = await client.put("/v1/business-profile", json={**base, "bid_cost": 800, "margin_pct": 12.5})
            assert saved.status_code == 200, saved.text
            assert (Decimal(str(saved.json()["bid_cost"])), Decimal(str(saved.json()["margin_pct"]))) == (
                Decimal("800"), Decimal("12.5"))
            kept = await client.put("/v1/business-profile", json=base)
            assert Decimal(str(kept.json()["bid_cost"])) == Decimal("800")
            cleared = await client.put("/v1/business-profile", json={**base, "bid_cost": None, "margin_pct": None})
            assert (cleared.json()["bid_cost"], cleared.json()["margin_pct"]) == (None, None)
            rejected = await client.put("/v1/business-profile", json={**base, "margin_pct": 150})
            assert rejected.status_code == 422

            # The company's ΑΦΜ is kept when a save leaves it out, shows its records, and must be valid.
            assert kept.json()["company_afm"] == afm
            assert kept.json()["company_records"] == [{"id": str(own), "name": f"ΕΜΕΙΣ {token}"}]
            wrong = afm[:8] + str((int(afm[8]) + 1) % 10)
            assert (await client.put("/v1/business-profile", json={**base, "company_afm": wrong})).status_code == 422
            spaced = await client.put("/v1/business-profile", json={**base, "company_afm": f" {afm[:3]} {afm[3:]} "})
            assert spaced.json()["company_afm"] == afm
            removed = await client.put("/v1/business-profile", json={**base, "company_afm": None})
            assert (removed.json()["company_afm"], removed.json()["company_records"]) == (None, [])
    finally:
        async with engine.begin() as conn:
            act_ids = [row["id"] for row in acts]
            await conn.execute(act_locations.delete().where(act_locations.c.act_id.in_(act_ids)))
            await conn.execute(act_cpv_codes.delete().where(act_cpv_codes.c.act_id.in_(act_ids)))
            await conn.execute(act_parties.delete().where(act_parties.c.act_id.in_(act_ids)))
            await conn.execute(procurement_acts.delete().where(procurement_acts.c.id.in_(act_ids)))
            # The profile saves above start a scoring run that may have scored these tenders.
            for table in ("tender_verdicts", "opportunity_scores", "process_members"):
                await conn.execute(sa.text(f"DELETE FROM {table} WHERE process_id = ANY(:ids)"),
                                   {"ids": list(processes.values())})
            await conn.execute(procurement_processes.delete().where(
                procurement_processes.c.id.in_(list(processes.values()))))
            await conn.execute(entity_identifiers.delete().where(entity_identifiers.c.entity_id == own))
            await conn.execute(entities.delete().where(
                entities.c.id.in_([buyer, other_buyer, supplier, repeat_buyer, rival, own])))
            await conn.execute(source_records.delete().where(source_records.c.id == source))
        await engine.dispose()
