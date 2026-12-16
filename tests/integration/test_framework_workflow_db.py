from __future__ import annotations

import asyncio
import os
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api.main import app
from packages.domain.tables import (
    act_cpv_codes,
    act_links,
    act_locations,
    act_parties,
    entities,
    framework_supplier_memberships,
    framework_watches,
    procurement_acts,
    procurement_processes,
    source_records,
)
from services.intelligence.frameworks import refresh_framework_memberships


DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


def _async_url() -> str:
    assert DATABASE_URL
    return DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)


async def _request(client: httpx.AsyncClient, method: str, url: str, **kwargs) -> httpx.Response:
    async with asyncio.timeout(20):
        return await client.request(method, url, **kwargs)


async def test_framework_scope_uses_process_taxonomy_validity_overlap_and_persistent_watch(monkeypatch):
    tenant_id = uuid.uuid4()
    source_id = uuid.uuid4()
    process_id = uuid.uuid4()
    framework_id = uuid.uuid4()
    second_framework_id = uuid.uuid4()
    call_off_id = uuid.uuid4()
    scope_notice_id = uuid.uuid4()
    supplier_id = uuid.uuid4()
    token = f"frameworkprobe{uuid.uuid4().hex[:10]}"
    cpv = "71354100"
    engine = create_async_engine(_async_url())

    monkeypatch.setenv("PROCINTEL_DEV_AUTH", "true")
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(tenant_id))
    monkeypatch.setenv("PROCINTEL_DEV_EMAIL", f"{token}@example.test")

    try:
        async with engine.begin() as conn:
            await conn.execute(source_records.insert().values(
                id=source_id,
                source_system="TEST",
                resource_type="FRAMEWORK_WORKFLOW",
                source_native_id=token,
                content_sha256=uuid.uuid4().hex * 2,
                payload_uri=f"test://{token}",
                fetched_at=datetime.now(timezone.utc),
                license_code="TEST",
                attribution_text="Framework workflow integration fixture",
                parse_status="PARSED",
            ))
            await conn.execute(procurement_processes.insert().values(
                id=process_id,
                public_id=token,
                title=f"{token} digital mapping framework",
            ))
            await conn.execute(entities.insert().values(
                id=supplier_id,
                entity_type="COMPANY",
                canonical_name=f"{token} framework supplier",
                normalized_name=f"{token.upper()} FRAMEWORK SUPPLIER",
                country_code="GR",
            ))
            await conn.execute(procurement_acts.insert(), [
                {
                    "id": framework_id,
                    "process_id": process_id,
                    "act_type": "CONTRACT",
                    "agreement_type": "FRAMEWORK_AGREEMENT",
                    "title": f"{token} συμφωνία πλαίσιο",
                    "publication_date": date(2020, 1, 15),
                    "start_date": date(2020, 2, 1),
                    "end_date": date(2027, 1, 31),
                    "amount_net": 1_000_000,
                    "framework_ceiling_amount": 1_000_000,
                    "source_record_id": source_id,
                },
                {
                    "id": call_off_id,
                    "process_id": process_id,
                    "act_type": "CONTRACT",
                    "agreement_type": "CALL_OFF",
                    "title": f"{token} εκτελεστική σύμβαση",
                    "publication_date": date(2026, 6, 10),
                    "start_date": date(2026, 6, 15),
                    "end_date": date(2026, 12, 31),
                    "amount_net": 100_000,
                    "amount_gross": 124_000,
                    "framework_ceiling_amount": None,
                    "source_record_id": source_id,
                },
                {
                    "id": second_framework_id,
                    "process_id": process_id,
                    "act_type": "CONTRACT",
                    "agreement_type": "FRAMEWORK_AGREEMENT",
                    "title": f"{token} δεύτερη συμφωνία πλαίσιο",
                    "publication_date": date(2020, 1, 16),
                    "start_date": date(2020, 2, 1),
                    "end_date": date(2027, 1, 31),
                    "amount_net": 800_000,
                    "framework_ceiling_amount": 800_000,
                    "source_record_id": source_id,
                },
                {
                    "id": scope_notice_id,
                    "process_id": process_id,
                    "act_type": "NOTICE",
                    "agreement_type": "STANDARD",
                    "title": f"{token} digital mapping services",
                    "publication_date": date(2020, 1, 10),
                    "start_date": None,
                    "end_date": None,
                    "amount_net": None,
                    "framework_ceiling_amount": None,
                    "source_record_id": source_id,
                },
            ])
            await conn.execute(act_cpv_codes.insert().values(
                act_id=scope_notice_id,
                cpv_code=cpv,
                is_primary=True,
                source_record_id=source_id,
            ))
            await conn.execute(act_locations.insert().values(
                id=uuid.uuid4(),
                act_id=scope_notice_id,
                nuts_code="EL303",
                municipality_name="Δήμος Αθηναίων",
                regional_unit_name="Κεντρικός Τομέας Αθηνών",
                place_text="Αθήνα",
                source_record_id=source_id,
            ))
            await conn.execute(act_parties.insert().values(
                id=uuid.uuid4(),
                act_id=framework_id,
                entity_id=supplier_id,
                party_role="SUPPLIER",
                amount=125_000,
                source_record_id=source_id,
            ))
            await conn.execute(act_links.insert().values(
                id=uuid.uuid4(),
                from_act_id=framework_id,
                to_act_id=call_off_id,
                link_type="EXECUTES",
                link_method="TEST",
                confidence=1,
                evidence={"fixture": "explicit framework call-off"},
                created_by="integration-test",
            ))
            assert await refresh_framework_memberships(conn) >= 1
            assert await refresh_framework_memberships(conn) >= 1
            membership_count = await conn.scalar(
                sa.select(sa.func.count())
                .select_from(framework_supplier_memberships)
                .where(
                    framework_supplier_memberships.c.framework_act_id == framework_id,
                    framework_supplier_memberships.c.supplier_entity_id == supplier_id,
                )
            )
            assert membership_count == 1
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            scoped = await _request(
                client,
                "GET",
                "/v1/frameworks",
                params={
                    "cpv_prefixes": cpv,
                    "keywords": "term-that-does-not-exist",
                    "nuts_code": "EL30",
                    "municipality": "Αθηναίων",
                    "amount_min": "500000",
                    "date_from": "2026-06-01",
                    "date_to": "2026-06-30",
                },
            )
            assert scoped.status_code == 200
            item = next(row for row in scoped.json()["frameworks"] if row["act_id"] == str(framework_id))
            second_item = next(
                row for row in scoped.json()["frameworks"]
                if row["act_id"] == str(second_framework_id)
            )
            assert item["cpv_codes"] == [cpv]
            assert second_item["cpv_codes"] == [cpv]
            assert item["valid_from"] == "2020-02-01"
            assert item["valid_until"] == "2027-01-31"
            assert item["watched"] is False
            assert item["call_off_count"] == 1
            assert Decimal(item["realized_spend"]) == Decimal("100000")
            assert [supplier["entity_id"] for supplier in item["suppliers"]] == [
                str(supplier_id)
            ]

            # Require both CPV and wording in AND modes, while keeping OR and
            # single-filter behavior. The scope notice holds the matching CPV.
            for mode, requested_cpv, keyword, included in (
                ("ANY", cpv, "term-that-does-not-exist", True),
                ("ALL", cpv, "term-that-does-not-exist", False),
                ("CPV_AND_KEYWORD", cpv, "term-that-does-not-exist", False),
                ("ALL", cpv, token, True),
                ("CPV_AND_KEYWORD", cpv, token, True),
                ("ALL", "00000000", token, False),
                ("ANY", "00000000", token, True),
                ("ALL", cpv, "", True),
                ("ALL", "", token, True),
            ):
                response = await _request(client, "GET", "/v1/frameworks", params={
                    "cpv_prefixes": requested_cpv,
                    "keywords": keyword,
                    "taxonomy_match": mode,
                })
                assert response.status_code == 200
                ids = {row["act_id"] for row in response.json()["frameworks"]}
                assert (str(framework_id) in ids) is included, (mode, requested_cpv, keyword)

            excluded_by_amount = await _request(
                client, "GET", "/v1/frameworks", params={
                    "cpv_prefixes": cpv,
                    "amount_min": "2000000",
                },
            )
            assert str(framework_id) not in {
                row["act_id"] for row in excluded_by_amount.json()["frameworks"]
            }
            excluded_by_location = await _request(
                client, "GET", "/v1/frameworks", params={
                    "cpv_prefixes": cpv,
                    "municipality": "Θεσσαλονίκη",
                },
            )
            assert str(framework_id) not in {
                row["act_id"] for row in excluded_by_location.json()["frameworks"]
            }
            excluded_by_keyword = await _request(
                client, "GET", "/v1/frameworks", params={
                    "cpv_prefixes": cpv,
                    "excluded_keywords": token,
                },
            )
            assert str(framework_id) not in {
                row["act_id"] for row in excluded_by_keyword.json()["frameworks"]
            }

            watched = await _request(
                client,
                "POST",
                f"/v1/frameworks/{framework_id}/watch",
                json={"notify_before_days": 120},
            )
            assert watched.status_code == 201
            after_watch = await _request(
                client, "GET", "/v1/frameworks", params={"cpv_prefixes": cpv}
            )
            watched_item = next(
                row for row in after_watch.json()["frameworks"] if row["act_id"] == str(framework_id)
            )
            assert watched_item["watched"] is True
            assert watched_item["notify_before_days"] == 120

            removed = await _request(
                client, "DELETE", f"/v1/frameworks/{framework_id}/watch"
            )
            assert removed.status_code == 204
            after_remove = await _request(
                client, "GET", "/v1/frameworks", params={"cpv_prefixes": cpv}
            )
            removed_item = next(
                row for row in after_remove.json()["frameworks"] if row["act_id"] == str(framework_id)
            )
            assert removed_item["watched"] is False
    finally:
        async with engine.begin() as conn:
            await conn.execute(sa.delete(framework_watches).where(
                framework_watches.c.framework_act_id == framework_id
            ))
            await conn.execute(sa.delete(act_cpv_codes).where(
                act_cpv_codes.c.act_id == scope_notice_id
            ))
            await conn.execute(sa.delete(act_locations).where(
                act_locations.c.act_id == scope_notice_id
            ))
            await conn.execute(sa.delete(framework_supplier_memberships).where(
                framework_supplier_memberships.c.framework_act_id.in_([
                    framework_id, second_framework_id,
                ])
            ))
            await conn.execute(sa.delete(act_links).where(
                sa.or_(
                    act_links.c.from_act_id.in_([
                        framework_id, second_framework_id, call_off_id,
                    ]),
                    act_links.c.to_act_id.in_([
                        framework_id, second_framework_id, call_off_id,
                    ]),
                )
            ))
            await conn.execute(sa.delete(act_parties).where(
                act_parties.c.act_id == framework_id
            ))
            await conn.execute(sa.delete(procurement_acts).where(
                procurement_acts.c.id.in_([
                    framework_id, second_framework_id, call_off_id, scope_notice_id,
                ])
            ))
            await conn.execute(sa.delete(procurement_processes).where(
                procurement_processes.c.id == process_id
            ))
            await conn.execute(sa.delete(source_records).where(source_records.c.id == source_id))
            await conn.execute(sa.delete(entities).where(entities.c.id == supplier_id))
        await engine.dispose()
