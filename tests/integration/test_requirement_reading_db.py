"""Can I bid? Opening a tender asks for a reading, the worker reads it, and the
verdict and the bid checklist use what was read."""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api.main import app
from packages.domain.tables import (
    act_identifiers,
    entities,
    procurement_acts,
    procurement_processes,
    source_records,
)
from services.intelligence import requirement_jobs
from services.intelligence.llm import LlmConfig
from services.intelligence.requirement_jobs import queue_recommended, run_next_reading

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")

TERMS = (
    "2.2.5 Οικονομική και χρηματοοικονομική επάρκεια. Οι οικονομικοί φορείς απαιτείται να έχουν μέσο γενικό "
    "ετήσιο κύκλο εργασιών για τις τρεις τελευταίες χρήσεις τουλάχιστον ίσο με το 100% της εκτιμώμενης αξίας. "
    "2.2.7 Πρότυπα διασφάλισης ποιότητας: πιστοποίηση ISO 27001:2022 σε ισχύ. Εγγύηση συμμετοχής 2% της αξίας."
)
ANSWER = {
    "deadline": "30/12/2026 15:00", "award_criterion": "Χαμηλότερη τιμή", "lots": None, "joint_bids": "Επιτρέπονται",
    "participation_guarantee": "2% της εκτιμώμενης αξίας", "turnover": "≥ 100% της εκτιμώμενης αξίας",
    "requirements": [
        {"kind": "TURNOVER", "requirement": "Μέσος γενικός ετήσιος κύκλος εργασιών τριετίας.",
         "threshold": "≥ 100% της εκτιμώμενης αξίας", "source": 2,
         "quote": "μέσο γενικό ετήσιο κύκλο εργασιών για τις τρεις τελευταίες χρήσεις",
         "company_status": "UNKNOWN", "company_reason": "Επιβεβαιώστε τον κύκλο εργασιών."},
        {"kind": "CERTIFICATE", "requirement": "Πιστοποίηση ISO 27001:2022 σε ισχύ.", "threshold": None,
         "source": 2, "quote": "πιστοποίηση ISO 27001:2022 σε ισχύ",
         "company_status": "NOT_MET", "company_reason": "Δεν φαίνεται στα στοιχεία."},
        {"kind": "GUARANTEE", "requirement": "Εγγύηση συμμετοχής.", "threshold": "2% της αξίας", "source": 2,
         "quote": "Εγγύηση συμμετοχής 2% της αξίας", "company_status": "UNKNOWN", "company_reason": "Κόστος."},
    ],
}


def model_client(calls: list[dict]) -> httpx.AsyncClient:
    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={
            "model": "test-model", "usage": {"input_tokens": 9000, "output_tokens": 1500},
            "output": [{"content": [{"type": "output_text", "text": json.dumps(ANSWER, ensure_ascii=False)}]}],
        })

    return httpx.AsyncClient(transport=httpx.MockTransport(respond))


async def test_opening_a_tender_reads_its_terms_once_and_the_verdict_uses_them(monkeypatch) -> None:
    engine = create_async_engine((DATABASE_URL or "").replace("postgresql://", "postgresql+asyncpg://", 1))
    tenant, other_tenant, source, buyer, document = (uuid.uuid4() for _ in range(5))
    token = uuid.uuid4().hex[:10]
    now = datetime.now(timezone.utc)
    names = ("tender", "request", "ahead", "too soon")
    processes = {name: uuid.uuid4() for name in names}
    acts = {name: uuid.uuid4() for name in names}
    config = LlmConfig(api_key="k", model="test-model", endpoint="https://llm.test/v1/responses")
    downloads: list[str] = []

    async def fake_download(conn, *, resource, adam, act_id, title=None, **_):
        downloads.append(adam)
        return None

    monkeypatch.setattr(requirement_jobs, "process_khmdhs_attachment", fake_download)
    monkeypatch.setenv("PROCINTEL_DEV_AUTH", "true")
    monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(tenant))
    monkeypatch.setenv("PROCINTEL_DEV_EMAIL", f"{token}@example.test")

    def act(name: str, act_type: str, deadline_days: int | None) -> dict:
        return {
            "id": acts[name], "process_id": processes[name], "act_type": act_type, "title": f"{token} {name}",
            "submission_date": now.date(), "publication_date": now.date(), "source_record_id": source,
            "submission_deadline": now + timedelta(days=deadline_days) if deadline_days is not None else None,
        }

    try:
        async with engine.begin() as conn:
            await conn.execute(
                sa.text("INSERT INTO tenants (id, name, plan) VALUES (:id, :name, 'PROFESSIONAL')"),
                [{"id": tenant, "name": token}, {"id": other_tenant, "name": f"{token}-other"}],
            )
            await conn.execute(sa.text(
                """
                INSERT INTO business_profiles (id, tenant_id, company_name, cpv_prefixes, keywords, nuts_codes,
                                               classification_version, company_afm)
                VALUES (gen_random_uuid(), :tenant, :name, ARRAY['72000000'], ARRAY[]::text[], ARRAY[]::text[], 1,
                        '800497651')
                """), {"tenant": tenant, "name": token})
            await conn.execute(source_records.insert().values(
                id=source, source_system="KHMDHS", resource_type="notice", source_native_id=token,
                content_sha256=uuid.uuid4().hex * 2, payload_uri=f"test://{token}", fetched_at=now,
                license_code="TEST", attribution_text="Reading fixture", parse_status="PARSED",
            ))
            await conn.execute(entities.insert().values(
                id=buyer, entity_type="PUBLIC_BODY", canonical_name=f"ΔΗΜΟΣ {token}", normalized_name=f"δημος {token}",
            ))
            await conn.execute(procurement_processes.insert(), [
                {"id": process_id, "public_id": f"{token}-{name}", "title": f"{token} {name}", "buyer_entity_id": buyer}
                for name, process_id in processes.items()
            ])
            await conn.execute(procurement_acts.insert(), [
                act("tender", "NOTICE", 20), act("request", "REQUEST", None),
                act("ahead", "NOTICE", 15), act("too soon", "NOTICE", 1),
            ])
            await conn.execute(act_identifiers.insert(), [
                {"id": uuid.uuid4(), "act_id": acts[name], "scheme": "ADAM", "value_raw": f"26PROC{token}{index}",
                 "value_normalized": f"26PROC{token}{index}".upper()}
                for index, name in enumerate(("tender", "ahead", "too soon"))
            ])
            await conn.execute(sa.text(
                """INSERT INTO documents (id, act_id, source_record_id, document_type, object_uri, sha256,
                                          text_extraction_status, title)
                   VALUES (:id, :act, :source, 'KHMDHS_NOTICE_PDF', :uri, :sha, 'TEXT_LAYER', 'Διακήρυξη')"""
            ), {"id": document, "act": acts["tender"], "source": source, "uri": f"test://{document}",
                "sha": uuid.uuid4().hex * 2})
            await conn.execute(sa.text(
                """INSERT INTO document_pages (id, document_id, page_number, text, extraction_method)
                   VALUES (gen_random_uuid(), :id, 1, 'Διακήρυξη ανοικτού διαγωνισμού για υπηρεσίες λογισμικού',
                           'TEXT_LAYER'),
                          (gen_random_uuid(), :id, 2, :terms, 'TEXT_LAYER')"""
            ), {"id": document, "terms": TERMS})
            await conn.execute(sa.text(
                """INSERT INTO tender_verdicts (tenant_id, process_id, verdict, headline, decided_by, certainty)
                   VALUES (:tenant, :ahead, 'GO', 'Αξίζει', 'GOOD_ODDS', 'MEDIUM'),
                          (:tenant, :soon, 'GO', 'Αξίζει', 'GOOD_ODDS', 'MEDIUM')"""
            ), {"tenant": tenant, "ahead": processes["ahead"], "soon": processes["too soon"]})

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api:
            tender = f"/v1/requirement-readings/{processes['tender']}"
            first = (await api.get(tender)).json()
            assert (first["status"], first["can_read"]) == ("NONE", True)
            asked = await api.post(tender)
            assert asked.status_code == 200, asked.text
            assert asked.json()["status"] == "QUEUED"
            assert (await api.post(tender)).json()["status"] == "QUEUED"  # asked twice, queued once
            # A request has no notice to read: nothing is queued.
            request = (await api.post(f"/v1/requirement-readings/{processes['request']}")).json()
            assert (request["status"], request["can_read"]) == ("NONE", False)

            calls: list[dict] = []
            async with engine.connect() as conn, model_client(calls) as client:
                assert await run_next_reading(conn, client, config=config) == "READ"
                assert await run_next_reading(conn, client, config=config) is None
            assert downloads == [f"26PROC{token}0".upper()] and len(calls) == 1
            assert "Σελίδα 2" in calls[0]["input"] or "σελίδα 2" in calls[0]["input"]

            read = (await api.get(tender)).json()
            assert read["status"] == "READ" and read["participation_guarantee"] == "2% της εκτιμώμενης αξίας"
            assert (read["pages_total"], read["pages_read"]) == (2, 2)
            turnover, certificate, guarantee = read["requirements"]
            assert (turnover["requirement_type"], turnover["page_number"], turnover["quote_found"]) == (
                "FINANCIAL", 2, "EXACT")
            assert turnover["document_title"] == "Διακήρυξη"
            # The model may not rule the company out on a certificate it cannot see.
            assert certificate["company_status"] == "UNKNOWN"

            # Another workspace has not read it.
            monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(other_tenant))
            assert (await api.get(tender)).json()["status"] == "NONE"
            monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(tenant))

            verdict = (await api.get(f"/v1/bid-reports/{processes['tender']}/verdict")).json()
            can_bid = next(answer for answer in verdict["answers"] if answer["key"] == "can_bid")
            assert "Διαβάσαμε τους όρους" in can_bid["answer"], can_bid
            assert "Κύκλος εργασιών: ≥ 100% της εκτιμώμενης αξίας, ISO 27001:2022" in can_bid["answer"], can_bid
            assert "Εγγύηση" not in can_bid["answer"]  # a cost, not something to have

            # Opened again with the same documents: not read again.
            assert (await api.post(tender)).json()["status"] == "READ"
            # Read before the reader listed lots, of a tender in two lots: read once more.
            async with engine.begin() as conn:
                await conn.execute(sa.text(
                    "UPDATE tender_requirement_readings SET result = (result - 'lot_list') "
                    "|| jsonb_build_object('lots', '2 τμήματα: Τμήμα 1 και Τμήμα 2') WHERE process_id = :id"
                ), {"id": processes["tender"]})
            assert (await api.post(tender)).json()["status"] == "QUEUED"
            async with engine.begin() as conn:
                await conn.execute(sa.text(
                    "UPDATE tender_requirement_readings SET status = 'READ', "
                    "result = result || jsonb_build_object('lot_list', '[]'::jsonb) WHERE process_id = :id"
                ), {"id": processes["tender"]})
            assert (await api.post(tender)).json()["status"] == "READ"
            # A new page changes the documents: read again.
            async with engine.begin() as conn:
                await conn.execute(sa.text(
                    """INSERT INTO document_pages (id, document_id, page_number, text, extraction_method)
                       VALUES (gen_random_uuid(), :id, 3, 'Συμπληρωματικοί όροι της διακήρυξης', 'TEXT_LAYER')"""
                ), {"id": document})
            assert (await api.post(tender)).json()["status"] == "QUEUED"
            async with engine.begin() as conn:
                await conn.execute(sa.text(
                    "UPDATE tender_requirement_readings SET status = 'READ' WHERE process_id = :id"
                ), {"id": processes["tender"]})

            # The bid checklist starts from what was read, with page and quote.
            assert (await api.post(f"/v1/bids/{processes['tender']}")).status_code in {200, 201}
            extracted = await api.post(f"/v1/document-intelligence/{processes['tender']}/extract-requirements")
            assert extracted.status_code == 200, extracted.text
            rows = {row["title"]: row for row in extracted.json()["requirements"]}
            assert set(rows) == {"Κύκλος εργασιών: ≥ 100% της εκτιμώμενης αξίας", "ISO 27001:2022",
                                 "Εγγύηση: 2% της αξίας"}
            assert rows["ISO 27001:2022"]["evidence_page"] == 2
            assert rows["ISO 27001:2022"]["requirement_type"] == "CERTIFICATE"

        # Read ahead: an open tender with a Go verdict and time left, once, within the day's limit.
        async with engine.connect() as conn:
            assert await queue_recommended(conn, tenant, now=now, per_day=5) == 1
            assert await queue_recommended(conn, tenant, now=now, per_day=5) == 0
            ahead = (await conn.execute(sa.text(
                "SELECT status, reason FROM tender_requirement_readings WHERE tenant_id = :t AND process_id = :p"
            ), {"t": tenant, "p": processes["ahead"]})).one()
            assert tuple(ahead) == ("QUEUED", "RECOMMENDED")
            assert await queue_recommended(conn, other_tenant, now=now, per_day=5) == 0
    finally:
        async with engine.begin() as conn:
            ids = list(processes.values())
            for statement in (
                "DELETE FROM bid_requirements WHERE bid_workspace_id IN "
                "(SELECT id FROM bid_workspaces WHERE process_id = ANY(:ids))",
                "DELETE FROM bid_workspaces WHERE process_id = ANY(:ids)",
                "DELETE FROM tender_requirement_readings WHERE process_id = ANY(:ids)",
                "DELETE FROM tender_verdicts WHERE process_id = ANY(:ids)",
                "DELETE FROM document_pages WHERE document_id = :document",
                "DELETE FROM document_act_links WHERE document_id = :document",
                "DELETE FROM documents WHERE id = :document",
                "DELETE FROM act_identifiers WHERE act_id IN (SELECT id FROM procurement_acts WHERE process_id = ANY(:ids))",
                "DELETE FROM process_members WHERE process_id = ANY(:ids)",
                "DELETE FROM procurement_acts WHERE process_id = ANY(:ids)",
                "DELETE FROM procurement_processes WHERE id = ANY(:ids)",
            ):
                await conn.execute(sa.text(statement), {"ids": ids, "document": document})
            await conn.execute(entities.delete().where(entities.c.id == buyer))
            await conn.execute(source_records.delete().where(source_records.c.id == source))
        await engine.dispose()
