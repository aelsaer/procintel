"""Changes to tracked tenders reach the owner the same night (plan item 1.4),
end to end: the owner tracks a tender, the night stores an amendment that
moves its deadline, the nightly step raises one alert with both dates and a
second run raises none; an award the next night is one more alert. The alert
is in the owner's inbox, the rule cannot be turned into another rule, and
another workspace gets nothing.

Skipped unless $DATABASE_URL points at an isolated test database.
"""

from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api.main import app
from services.alerts.delivery import LogDeliveryChannel
from services.alerts.tracked import notify_tracked_changes

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


def at(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc)


async def test_a_tracked_tenders_moved_deadline_and_award_reach_the_owner_once(monkeypatch):
    engine = create_async_engine(DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1))
    ids = {name: uuid.uuid4() for name in ("tenant", "other", "buyer", "source", "process", "untracked",
                                           "notice", "amendment", "award", "loose")}
    token = ids["tenant"].hex[:10]
    published = date.today() - timedelta(days=10)
    params = dict(ids, token=token, now=datetime.now(timezone.utc), published=published,
                  first_due=at(published + timedelta(days=30)), new_due=at(published + timedelta(days=44)))
    monkeypatch.setenv("PROCINTEL_DEV_AUTH", "true")
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(ids["tenant"]))
    monkeypatch.setenv("PROCINTEL_DEV_EMAIL", f"{token}@example.test")
    for name in ("SMTP_HOST", "SMTP_FROM_ADDRESS"):
        monkeypatch.delenv(name, raising=False)

    async def run(statements: list[str]) -> None:
        async with engine.begin() as conn:
            for statement in statements:
                await conn.execute(sa.text(statement), params)

    def act(name: str, act_type: str, process: str, extra_columns: str = "", extra_values: str = "") -> list[str]:
        return [
            f"INSERT INTO procurement_acts (id, process_id, act_type, title, publication_date, source_record_id"
            f"{extra_columns}) VALUES (:{name}, :{process}, '{act_type}', 'Πληροφοριακό σύστημα ' || :token, "
            f"CAST(:published AS date) + {'0' if name == 'notice' else '9'}, :source{extra_values})",
            f"INSERT INTO act_identifiers (id, act_id, scheme, value_raw, value_normalized) VALUES "
            f"(gen_random_uuid(), :{name}, 'ADAM', upper(:token) || '{name[:3].upper()}', "
            f"upper(:token) || '{name[:3].upper()}')",
        ]

    async def nightly():
        async with engine.connect() as conn:
            return await notify_tracked_changes(conn, delivery_channel=LogDeliveryChannel())

    async def alerts(tenant: uuid.UUID) -> list:
        async with engine.connect() as conn:
            return (await conn.execute(sa.text(
                "SELECT e.payload, r.system_kind FROM alert_events e JOIN alert_rules r ON r.id = e.alert_rule_id "
                "WHERE r.tenant_id = :tenant AND e.event_type = 'tender.changed' ORDER BY e.triggered_at"),
                {"tenant": tenant})).all()

    try:
        await run([
            "INSERT INTO tenants (id, name, plan) VALUES (:tenant, :token, 'PROFESSIONAL'), "
            "(:other, :token || '-other', 'PROFESSIONAL')",
            "INSERT INTO entities (id, entity_type, canonical_name, normalized_name, country_code) VALUES "
            "(:buyer, 'PUBLIC_BODY', 'ΔΗΜΟΣ ' || :token, 'δημος ' || :token, 'GR')",
            "INSERT INTO source_records (id, source_system, resource_type, source_native_id, content_sha256, "
            "payload_uri, fetched_at, license_code, attribution_text, parse_status) VALUES (:source, 'KHMDHS', "
            "'notice', :token, md5(:token) || md5(:token), 'test://' || :token, :now, 'TEST', 'Tracked fixture', "
            "'PARSED')",
            "INSERT INTO procurement_processes (id, public_id, title, buyer_entity_id) VALUES "
            "(:process, :token || '-tracked', 'Πληροφοριακό σύστημα ' || :token, :buyer), "
            "(:untracked, :token || '-untracked', 'Άλλος διαγωνισμός ' || :token, :buyer)",
            *act("notice", "NOTICE", "process", ", submission_deadline, amount_net", ", :first_due, 200000"),
            *act("loose", "NOTICE", "untracked", ", submission_deadline", ", :first_due"),
        ])

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api:
            # The owner tracks the tender: what it has now is recorded, not alerted.
            response = await api.post("/v1/workspace/pipeline", json={"process_id": str(ids["process"])})
            assert response.status_code in (200, 201), response.text
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT set_config('app.tenant_id', :tenant, false)"),
                                   {"tenant": str(ids["tenant"])})
                state = (await conn.execute(sa.text(
                    "SELECT seen, deadline FROM tracked_tender_checks WHERE process_id = :process"),
                    {"process": ids["process"]})).one()
            assert state.deadline == params["first_due"]
            assert state.seen == [f"PUBLISHED:{ids['notice']}"]

            # The first night: nothing has changed yet.
            first = await nightly()
            assert first.failed == 0
            assert await alerts(ids["tenant"]) == []

            # The next night stores an amendment that moves the deadline by two weeks.
            await run([
                *act("amendment", "NOTICE", "process", ", submission_deadline, amount_net",
                     ", :new_due, 200000"),
                "INSERT INTO act_links (id, from_act_id, to_act_id, link_type, link_method, confidence, evidence, "
                "created_by) VALUES (gen_random_uuid(), :amendment, :notice, 'AMENDS', 'TEST', 1, '{}', 'test')",
            ])
            moved = await nightly()
            assert moved.failed == 0 and moved.by_kind.get("DEADLINE_MOVED") == 1
            rows = await alerts(ids["tenant"])
            assert len(rows) == 1
            payload, kind = rows[0]
            assert kind == "TRACKED_TENDERS"
            assert payload["kind"] == "DEADLINE_MOVED"
            assert payload["text"] == (f"Η προθεσμία μετατέθηκε: από {(published + timedelta(days=30)).strftime('%d/%m/%Y')} "
                                       f"σε {(published + timedelta(days=44)).strftime('%d/%m/%Y')}.")
            assert payload["deadline_from"].startswith(str(published + timedelta(days=30)))
            assert payload["deadline_to"].startswith(str(published + timedelta(days=44)))
            assert payload["title"] == f"Πληροφοριακό σύστημα {token}"
            assert payload["process_id"] == str(ids["process"])

            # The same night run again: nothing new.
            again = await nightly()
            assert again.alerts == 0 and len(await alerts(ids["tenant"])) == 1

            # An award the night after: one more alert.
            await run([*act("award", "AWARD", "process", ", amount_net", ", 180000")])
            await nightly()
            rows = await alerts(ids["tenant"])
            assert [row.payload["kind"] for row in rows] == ["DEADLINE_MOVED", "AWARDED"]
            assert rows[1].payload["text"] == "Κατακύρωση με 180.000 €."
            # The untracked tender and the other workspace got nothing.
            assert await alerts(ids["other"]) == []
            assert not any(row.payload["process_id"] == str(ids["untracked"]) for row in rows)

            # The inbox shows the change.
            inbox = (await api.get("/v1/alert-rules/events")).json()
            mine = [event for event in inbox if event["event_type"] == "tender.changed"]
            assert {event["payload"]["kind"] for event in mine} == {"DEADLINE_MOVED", "AWARDED"}

            # The rule can be paused but not turned into a rule for every new tender.
            rules = (await api.get("/v1/alert-rules")).json()
            (rule,) = [rule for rule in rules if rule["system_kind"] == "TRACKED_TENDERS"]
            body = {key: rule[key] for key in ("name", "schedule", "delivery_channels", "timezone", "digest_time")}
            body.update(event_types=["opportunity.created"], filters={"cpv_prefixes": ["72"]}, is_active=False,
                        name="Όλα", targets=[])
            changed = await api.put(f"/v1/alert-rules/{rule['id']}", json=body)
            assert changed.status_code == 200, changed.text
            assert changed.json()["event_types"] == ["tender.changed"] and changed.json()["filters"] == {}
            assert changed.json()["name"] == rule["name"] and changed.json()["is_active"] is False
            # And no other rule can carry this event type.
            refused = await api.post("/v1/alert-rules", json={**body, "event_types": ["tender.changed"],
                                                              "name": "Δικός μου"})
            assert refused.status_code == 422

            # Paused: tomorrow's change is recorded but not alerted, so resuming does not replay it.
            await run([
                "UPDATE procurement_acts SET source_details = jsonb_build_object('cancelled', true, "
                "'cancellation_date', CAST(:published AS date) + 12) WHERE id = :award",
            ])
            paused = await nightly()
            assert paused.changes == 1 and paused.alerts == 0
            assert len(await alerts(ids["tenant"])) == 2
    finally:
        async with engine.begin() as conn:
            for statement in (
                "DELETE FROM alert_events WHERE alert_rule_id IN (SELECT id FROM alert_rules "
                "WHERE tenant_id IN (:tenant, :other))",
                "DELETE FROM alert_delivery_targets WHERE alert_rule_id IN (SELECT id FROM alert_rules "
                "WHERE tenant_id IN (:tenant, :other))",
                "DELETE FROM alert_rules WHERE tenant_id IN (:tenant, :other)",
                "DELETE FROM tracked_tender_checks WHERE tenant_id IN (:tenant, :other)",
                "DELETE FROM opportunity_pipeline_history WHERE tenant_id IN (:tenant, :other)",
                "DELETE FROM opportunity_pipeline_items WHERE tenant_id IN (:tenant, :other)",
                "DELETE FROM bid_workspaces WHERE tenant_id IN (:tenant, :other)",
                "DELETE FROM audit_log WHERE tenant_id IN (:tenant, :other)",
                "DELETE FROM act_links WHERE from_act_id = :amendment",
                "DELETE FROM act_identifiers WHERE act_id IN (:notice, :amendment, :award, :loose)",
                "DELETE FROM procurement_acts WHERE process_id IN (:process, :untracked)",
                "DELETE FROM procurement_processes WHERE id IN (:process, :untracked)",
                "DELETE FROM entities WHERE id = :buyer",
                "DELETE FROM source_records WHERE id = :source",
            ):
                await conn.execute(sa.text(statement), params)
        await engine.dispose()
