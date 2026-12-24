"""The analytics assistant on a real database: "who won the most contracts" by
the question's subject, one count per tender, payments left out, an amended
contract counted once at its latest total, dates the data actually carries,
sole traders counted without their name; and the chat endpoint end to end,
with a scripted model calling the real tools."""

from __future__ import annotations

import json
import os
import random
import uuid
from datetime import date, datetime, timezone

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from packages.domain.tables import (
    act_cpv_codes,
    act_links,
    act_parties,
    entities,
    entity_company_snapshots,
    entity_identifiers,
    procurement_acts,
    procurement_processes,
    saas_plans,
    source_records,
    tenant_subscriptions,
    tenants,
)
from apps.api import assistant_tools
from services.analytics import top_suppliers as ts
from services.analytics.market_scope import Scope
from services.assistant import agent, queries
from services.assistant.context import Context, PageFilters, Workspace

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


def _call(name, arguments, call_id):
    return {"type": "function_call", "call_id": call_id, "name": name, "arguments": json.dumps(arguments)}


def _message(text):
    return {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}


async def test_top_suppliers_by_topic_count_value_and_privacy(monkeypatch):
    token = f"topsup{uuid.uuid4().hex[:10]}"
    # A CPV division that does not exist, so other rows in the database never match.
    topic_code, loose_code, other_code, excluding_code = (
        f"{division}{random.randrange(10000, 99999)}{last}"
        for division, last in (("99", 7), ("99", 3), ("98", 1), ("97", 9)))
    afm_a, afm_b = (f"{random.randrange(10**8, 10**9)}" for _ in range(2))
    source_id = uuid.uuid4()
    buyer, alpha, beta, person, outsider, company_arm = (uuid.uuid4() for _ in range(6))
    tenant_id, plan_code = uuid.uuid4(), f"TEST_ASSISTANT_{uuid.uuid4().hex[:8]}"
    processes: list[uuid.UUID] = []
    acts: list[uuid.UUID] = []
    engine = create_async_engine(DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1))

    async def act(conn, process_id, act_type, *, title, cpv, day, amount, supplier):
        act_id = uuid.uuid4()
        await conn.execute(procurement_acts.insert().values(
            id=act_id, process_id=process_id, act_type=act_type, title=title, publication_date=day,
            submission_date=day, amount_net=amount, source_record_id=source_id,
        ))
        await conn.execute(act_cpv_codes.insert().values(
            act_id=act_id, cpv_code=cpv, is_primary=True, source_record_id=source_id,
        ))
        await conn.execute(act_parties.insert().values(
            id=uuid.uuid4(), act_id=act_id, entity_id=supplier, party_role="SUPPLIER", amount=amount,
            source_record_id=source_id,
        ))
        acts.append(act_id)
        return act_id

    async def tender(conn, *, title, cpv, day, amount, supplier, contract=False, payment=False, amended_to=None):
        process_id = uuid.uuid4()
        await conn.execute(procurement_processes.insert().values(
            id=process_id, public_id=f"{token}-{process_id}", title=title, buyer_entity_id=buyer,
        ))
        processes.append(process_id)
        await act(conn, process_id, "AWARD", title=title, cpv=cpv, day=day, amount=amount, supplier=supplier)
        if contract:  # the same tender's contract, a little higher: counted once, at the higher amount
            await act(conn, process_id, "CONTRACT", title=title, cpv=cpv, day=day, amount=amount + 500,
                      supplier=supplier)
        if payment:  # a payment order to the same supplier is not a contract
            await act(conn, process_id, "PAYMENT", title=title, cpv=cpv, day=day, amount=999_999,
                      supplier=supplier)
        if amended_to:  # the contract, then an amendment stating its new total
            original = await act(conn, process_id, "CONTRACT", title=title, cpv=cpv, day=day, amount=amount,
                                 supplier=supplier)
            amendment = await act(conn, process_id, "CONTRACT", title=f"1η τροποποίηση {title}", cpv=cpv,
                                  day=day, amount=amended_to, supplier=supplier)
            await conn.execute(act_links.insert().values(
                id=uuid.uuid4(), from_act_id=amendment, to_act_id=original, link_type="AMENDS",
                link_method="TEST", confidence=1, evidence={}, created_by="test",
            ))

    try:
        async with engine.begin() as conn:
            await conn.execute(source_records.insert().values(
                id=source_id, source_system="TEST", resource_type="TOP_SUPPLIERS", source_native_id=token,
                content_sha256=uuid.uuid4().hex * 2, payload_uri=f"test://{token}",
                fetched_at=datetime.now(timezone.utc), parse_status="PARSED",
            ))
            await conn.execute(sa.text(
                "INSERT INTO cpv_codes (code, prefix_2, prefix_3, prefix_4, prefix_5, description_el) "
                "VALUES (:code, LEFT(:code, 2), LEFT(:code, 3), LEFT(:code, 4), LEFT(:code, 5), :description)"
            ), [
                {"code": topic_code, "description": f"Υπηρεσίες υποστήριξης {token}"},
                # Both words, far apart and reversed: not the topic.
                {"code": loose_code,
                 "description": f"Υπηρεσίες {token}: ανάπτυξη, διαδίκτυο, εκπαίδευση και υποστήριξη"},
                {"code": other_code, "description": f"Κατασκευαστικές εργασίες {token}"},
                # Names the topic only as what it leaves out.
                {"code": excluding_code, "description": f"Εξοπλισμός (εκτός από υπηρεσίες υποστήριξης {token})"},
            ])
            await conn.execute(entities.insert(), [
                {"id": buyer, "entity_type": "PUBLIC_ORGANIZATION", "canonical_name": f"{token} Δήμος",
                 "normalized_name": f"{token.upper()} ΔΗΜΟΣ"},
                # A longer name holding the buyer's name, busier: the buyer's own name still wins.
                {"id": company_arm, "entity_type": "PUBLIC_ORGANIZATION",
                 "canonical_name": f"{token} Δήμος Ανώνυμη Αναπτυξιακή Εταιρεία",
                 "normalized_name": f"{token.upper()} ΔΗΜΟΣ ΑΝΩΝΥΜΗ ΑΝΑΠΤΥΞΙΑΚΗ ΕΤΑΙΡΕΙΑ"},
                {"id": alpha, "entity_type": "COMPANY", "canonical_name": f"{token} ΑΛΦΑ ΑΕ",
                 "normalized_name": f"{token} αλφα αε"},
                # No legal form in the name; ΓΕΜΗ says it is a company.
                {"id": beta, "entity_type": "COMPANY", "canonical_name": f"{token} Beta Solutions",
                 "normalized_name": f"{token} beta solutions"},
                {"id": person, "entity_type": "COMPANY", "canonical_name": f"ΓΕΩΡΓΙΟΣ {token}ΟΠΟΥΛΟΣ",
                 "normalized_name": f"γεωργιος {token}οπουλος"},
                {"id": outsider, "entity_type": "COMPANY", "canonical_name": f"{token} ΕΚΤΟΣ ΑΕ",
                 "normalized_name": f"{token} εκτος αε"},
            ])
            await conn.execute(entity_identifiers.insert(), [
                {"id": uuid.uuid4(), "entity_id": alpha, "scheme": "AFM", "value_raw": afm_a, "value_normalized": afm_a,
                 "confidence": 0.5},
                # A merged record's two numbers run together: never shown as the ΑΦΜ.
                {"id": uuid.uuid4(), "entity_id": alpha, "scheme": "AFM", "value_raw": afm_a + afm_b,
                 "value_normalized": afm_a + afm_b, "confidence": 1.0},
                {"id": uuid.uuid4(), "entity_id": beta, "scheme": "AFM", "value_raw": afm_b, "value_normalized": afm_b,
                 "confidence": 1.0},
            ])
            await conn.execute(entity_company_snapshots.insert().values(
                id=uuid.uuid4(), entity_id=beta, official_name=f"{token} Beta Solutions",
                legal_form="ΑΝΩΝΥΜΗ ΕΤΑΙΡΕΙΑ", observed_at=datetime.now(timezone.utc),
                valid_from=datetime.now(timezone.utc), is_current=True,
            ))
            in_2026 = date(2026, 6, 1)
            await tender(conn, title=f"Συντήρηση {token}", cpv=topic_code, day=in_2026, amount=10_000,
                         supplier=alpha, contract=True, payment=True)
            # Matched by title only: its CPV is elsewhere.
            await tender(conn, title=f"Υποστήριξη του {token} για έναν χρόνο", cpv=other_code, day=in_2026,
                         amount=5_000, supplier=alpha)
            await tender(conn, title=f"Παλιά σύμβαση {token}", cpv=topic_code, day=date(2024, 2, 1),
                         amount=1_000, supplier=alpha)
            await tender(conn, title=f"Μεγάλο έργο {token}", cpv=topic_code, day=in_2026, amount=90_000,
                         supplier=beta)
            await tender(conn, title=f"Αναβάθμιση {token}", cpv=topic_code, day=date(2025, 5, 1), amount=40_000,
                         supplier=beta, amended_to=60_000)
            # A typing slip: an ΑΔΑΜ-like number typed as the value. The tender counts, its value does not.
            await tender(conn, title=f"Αναλώσιμα {token}", cpv=topic_code, day=date(2023, 3, 1),
                         amount=702_410_103_004, supplier=beta)
            for index in range(8):
                arm_process = uuid.uuid4()
                await conn.execute(procurement_processes.insert().values(
                    id=arm_process, public_id=f"{token}-arm-{index}", title=f"Άλλο {token}",
                    buyer_entity_id=company_arm,
                ))
                processes.append(arm_process)
            await conn.execute(tenants.insert().values(id=tenant_id, name="Assistant test", plan="ENTERPRISE"))
            await conn.execute(saas_plans.insert().values(
                code=plan_code, name="Assistant test", description="test", entitlements={"ai_reports_month": -1},
                is_public=False,
            ))
            await conn.execute(tenant_subscriptions.insert().values(
                id=uuid.uuid4(), tenant_id=tenant_id, plan_code=plan_code, status="ACTIVE",
            ))
            await tender(conn, title=f"Μικρό έργο {token}", cpv=topic_code, day=in_2026, amount=2_000,
                         supplier=person)
            await tender(conn, title=f"Ανάπτυξη {token}", cpv=loose_code, day=in_2026, amount=50_000,
                         supplier=outsider)
            # A joint venture: one contract of 30.000 with two winners, each with its own share.
            joint_process = uuid.uuid4()
            await conn.execute(procurement_processes.insert().values(
                id=joint_process, public_id=f"{token}-joint", title=f"Κοινοπραξία {token}", buyer_entity_id=buyer,
            ))
            processes.append(joint_process)
            joint = await act(conn, joint_process, "CONTRACT", title=f"Κοινοπραξία {token}", cpv=other_code,
                              day=date(2022, 4, 1), amount=30_000, supplier=alpha)
            await conn.execute(act_parties.update().where(act_parties.c.act_id == joint).values(amount=18_000))
            await conn.execute(act_parties.insert().values(
                id=uuid.uuid4(), act_id=joint, entity_id=beta, party_role="SUPPLIER", amount=12_000,
                source_record_id=source_id,
            ))

        async with engine.connect() as conn:
            scope = await ts.topic_scope(conn, f"υποστήριξη {token}")
            assert scope.cpv_codes == [(topic_code, f"Υπηρεσίες υποστήριξης {token}")]
            filters = dict(cpv_likes=scope.cpv_likes, title_patterns=[scope.title_pattern],
                           title_prefilters=scope.title_prefilters)

            period = await ts.top_suppliers(conn, **filters, date_from=date(2026, 1, 1), date_to=date(2026, 12, 31))
            by_name = {row["canonical_name"]: row for row in period}
            assert set(by_name) == {f"{token} ΑΛΦΑ ΑΕ", f"{token} Beta Solutions", ts.SOLE_TRADER}
            alpha_row = by_name[f"{token} ΑΛΦΑ ΑΕ"]
            # Award + contract + payment of one tender count once, at the contract's amount.
            assert (alpha_row["contracts"], alpha_row["recorded_value"], alpha_row["afm"]) == (2, 15_500, afm_a)
            assert period[0]["canonical_name"] == f"{token} ΑΛΦΑ ΑΕ"  # most contracts first
            assert by_name[f"{token} Beta Solutions"]["afm"] == afm_b
            hidden = by_name[ts.SOLE_TRADER]
            assert (hidden["afm"], hidden["entity_id"], hidden["sole_trader"]) == (None, None, True)

            everything = await ts.top_suppliers(conn, **filters)
            assert {row["canonical_name"]: row["contracts"] for row in everything}[f"{token} ΑΛΦΑ ΑΕ"] == 3
            beta_all = next(row for row in everything if row["canonical_name"] == f"{token} Beta Solutions")
            assert (beta_all["contracts"], beta_all["recorded_value"]) == (3, 150_000)

            by_value = await ts.top_suppliers(conn, **filters, date_from=date(2026, 1, 1), order=ts.VALUE)
            assert by_value[0]["canonical_name"] == f"{token} Beta Solutions"

            in_2025 = await ts.top_suppliers(conn, **filters, date_from=date(2025, 1, 1), date_to=date(2025, 12, 31))
            # The amended contract counts once, at the amendment's total, not 40.000 + 60.000.
            assert [(row["canonical_name"], row["contracts"], row["recorded_value"]) for row in in_2025] == [
                (f"{token} Beta Solutions", 1, 60_000)]

            scope = Scope(cpv_likes=tuple(filters["cpv_likes"]), title_patterns=tuple(filters["title_patterns"]),
                          title_prefilters=tuple(filters["title_prefilters"]), date_from=date(2026, 1, 1))
            buyers = await queries.top_buyers(conn, scope)
            assert [(row["buyer_name"], row["tenders"], row["suppliers"]) for row in buyers] == [
                (f"{token} Δήμος", 4, 3)]
            summary = await queries.market_summary(conn, scope)
            assert summary["overall"]["tenders"] == 4 and summary["overall"]["winners"] == 3
            # ΑΛΦΑ won 2 of the 4; the first five together all 4.
            assert (summary["overall"]["top_winner_share_pct"], summary["overall"]["top5_winners_share_pct"]) == (
                50.0, 100.0)
            assert [year["year"] for year in summary["by_year"]] == [2026]
            # A tender with two winners counts its value once (the 5.000 tender shares the code).
            joint_market = await queries.market_summary(conn, Scope(cpv_likes=(f"{other_code}%",)))
            assert {key: joint_market["overall"][key] for key in ("tenders", "recorded_value", "winners")} == {
                "tenders": 2, "recorded_value": 35_000, "winners": 2}
            # The shared tender counts once for the first five: 100%, not 150%.
            assert joint_market["overall"]["top5_winners_share_pct"] == 100.0
            assert [(year["year"], year["recorded_value"]) for year in joint_market["by_year"]] == [
                (2022, 30_000), (2026, 5_000)]
            # A company's buyers: its own share of each tender, contracts over awards, no payments.
            alpha_record = await queries.company_record(conn, str(alpha))
            assert (alpha_record["tenders"], alpha_record["value"], alpha_record["buyers"]) == (4, 34_500, 1)
            assert alpha_record["by_buyer"] == [{"key": str(buyer), "label": f"{token} Δήμος", "tenders": 4,
                                                 "value": 34_500}]
            # Two codes, two tenders each; no locations, so no region.
            assert sorted((item["tenders"], item["value"]) for item in alpha_record["by_cpv"]) == [
                (2, 11_500), (2, 23_000)]
            assert alpha_record["by_region"] == []
            beta_record = await queries.company_record(conn, str(beta), breakdowns=False)
            assert (beta_record["tenders"], beta_record["value"]) == (4, 162_000)
            # The changes answer keeps the first version, whose amendments it follows.
            changes = await queries.contract_changes(conn, Scope(cpv_likes=(f"{topic_code}%",)))
            assert changes["contracts"] == 2

            found = await queries.find_entities(conn, f"{token} δήμος", kind="BUYER")
            assert found[0]["id"] == str(buyer) and found[0]["exactness"] >= 0.9
            people = await queries.find_entities(conn, f"γεωργιος {token}οπουλος", kind="COMPANY")
            assert people and people[0]["sole_trader"] and people[0]["id"] is None
            assert f"{token}ΟΠΟΥΛΟΣ" not in json.dumps(people, ensure_ascii=False).upper()

            # Two companies side by side: by name and by ΑΦΜ (the same one twice counts once).
            context = Context(conn=conn, workspace=Workspace(tenant_id=tenant_id), page=PageFilters(),
                              today=date(2026, 12, 23))
            everywhere = {"topic": None, "date_from": None, "date_to": None, "whole_history": True, "region": None}
            compared = await assistant_tools._compare_companies(context, {
                **everywhere, "companies": [f"{token} ΑΛΦΑ ΑΕ", afm_b, f"{token} beta solutions"]})
            assert [(row["name"], row["afm"], row["tenders_won"], row["recorded_value"], row["buyers"],
                     row["value_per_tender"]) for row in compared.data["companies"]] == [
                (f"{token} ΑΛΦΑ ΑΕ", afm_a, 4, 34_500, 1, 8_625), (f"{token} Beta Solutions", afm_b, 4, 162_000, 1, 40_500)]
            assert compared.data["scope"]["subject"] == "όλα τα αντικείμενα"
            assert f"{topic_code} Υπηρεσίες υποστήριξης {token}" in compared.data["companies"][0]["top_fields"]
            assert compared.data["shared_buyers"] == {"count": 1, "top": [{"buyer": f"{token} Δήμος", "per_company": {
                f"{token} ΑΛΦΑ ΑΕ": {"tenders": 4, "recorded_value": 34_500},
                f"{token} Beta Solutions": {"tenders": 4, "recorded_value": 162_000}}}]}
            assert compared.data["met_in_tenders"] == [{"company": f"{token} ΑΛΦΑ ΑΕ",
                                                        "against": f"{token} Beta Solutions", "tenders_met": 0,
                                                        "company_won": 0, "company_lost": 0}]
            assert [row["entity_id"] for row in compared.table["rows"]] == [str(alpha), str(beta)]
            assert compared.table["link"] == {"key": "name", "href": "/companies/{entity_id}"}
            # In a subject and a year: ΑΛΦΑ's title-only match counts, its 2024 tender does not.
            in_topic = await assistant_tools._compare_companies(context, {
                **everywhere, "whole_history": False, "topic": f"υποστήριξη {token}", "date_from": "2026-01-01",
                "date_to": "2026-12-31", "companies": [f"{token} ΑΛΦΑ ΑΕ", f"{token} Beta Solutions"]})
            assert [(row["tenders_won"], row["recorded_value"]) for row in in_topic.data["companies"]] == [
                (2, 15_500), (1, 90_000)]
            # A sole trader is not compared, and its name is not repeated.
            refused = await assistant_tools._compare_companies(context, {
                **everywhere, "companies": [f"γεωργιος {token}οπουλος", f"{token} ΑΛΦΑ ΑΕ"]})
            assert "sole_trader" in refused.data
            assert f"{token}ΟΠΟΥΛΟΣ" not in json.dumps(refused.data, ensure_ascii=False).upper()
            alone = await assistant_tools._compare_companies(context, {**everywhere, "companies": [afm_b]})
            assert "not_found" in alone.data

        # The chat endpoint end to end: the scripted model asks the real tools.
        turns = [
            [_call("top_suppliers", {"topic": f"υποστήριξη {token}", "date_from": "2026-01-01",
                                     "date_to": "2026-12-31", "whole_history": False, "region": None,
                                     "buyer": None, "rank_by": "COUNT", "limit": None}, "c1"),
             _call("top_buyers", {"topic": f"υποστήριξη {token}", "date_from": "2026-01-01", "date_to": None,
                                  "whole_history": False, "region": None, "rank_by": "COUNT", "limit": None}, "c2")],
            [_message(f"Πρώτη η {token} ΑΛΦΑ ΑΕ με 2 διαγωνισμούς και 15,5 χιλ. €.")],
            [_call("buyer_profile", {"buyer": f"{token} Δήμος"}, "c3")],
            [_message("Ο φορέας έχει 5 διαγωνισμούς.")],
            [_call("company_profile", {"company": f"{token} ΑΛΦΑ ΑΕ"}, "c4")],
            [_message("Η εταιρεία κέρδισε 4 διαγωνισμούς.")],
        ]
        sent = []

        async def scripted(_client, **kwargs):
            sent.append(kwargs)
            return {"output": turns.pop(0), "usage": {"input_tokens": 1, "output_tokens": 1}}

        monkeypatch.setattr(agent, "respond", scripted)
        monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
        monkeypatch.setenv("PROCINTEL_DEV_AUTH", "1")
        monkeypatch.setenv("PROCINTEL_DEV_TENANT_ID", str(tenant_id))
        from apps.api.main import app

        question = f"Ποιοι ΑΦΜ πήραν τις περισσότερες συμβάσεις για υποστήριξη {token} φέτος;"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/v1/intelligence/assistant", json={
                "question": question, "cpv_prefixes": ["45"], "date_from": "2026-12-01", "date_to": "2026-12-31",
            })
            assert response.status_code == 200, response.text
            body = response.json()
            follow = await client.post("/v1/intelligence/assistant", json={
                "question": "και ο φορέας;",
                "history": [{"role": "user", "text": question}, {"role": "assistant", "text": body["answer"]}],
            })
            company = await client.post("/v1/intelligence/assistant", json={"question": "και η ΑΛΦΑ;"})
        assert body["answer"] == f"Πρώτη η {token} ΑΛΦΑ ΑΕ με 2 διαγωνισμούς και 15,5 χιλ. €."
        assert body["unverified_numbers"] == [] and body["intent"] == "TOP_SUPPLIERS"
        assert [tool["name"] for tool in body["tools"]] == ["top_suppliers", "top_buyers"]
        assert all(tool["ok"] for tool in body["tools"])
        suppliers_table, buyers_table = body["tables"]
        assert suppliers_table["rows"][0]["name"] == f"{token} ΑΛΦΑ ΑΕ"
        assert suppliers_table["rows"][0]["afm"] == afm_a
        assert suppliers_table["link"] == {"key": "name", "href": "/companies/{entity_id}"}
        assert ts.SOLE_TRADER in [row["name"] for row in suppliers_table["rows"]]
        assert f"{token}ΟΠΟΥΛΟΣ" not in response.text.upper()
        assert buyers_table["rows"][0]["buyer_id"] == str(buyer)
        assert body["suggestions"] and len(body["suggestions"]) <= 4
        # The rows shown, with their ids, for "ο πρώτος" in the next question.
        assert body["memory"].startswith("[Στοιχεία της απάντησης:") and str(alpha) in body["memory"]
        assert str(buyer) in body["memory"]
        # What the model was told about its results: the question's subject and period, not the page's.
        tool_output = json.loads(next(item["output"] for item in sent[1]["input_items"]
                                      if item.get("type") == "function_call_output" and item["call_id"] == "c1"))
        assert tool_output["scope"]["period"] == "από 1/1/2026 έως 31/12/2026"
        assert topic_code in tool_output["scope"]["method"]

        assert follow.status_code == 200, follow.text
        followed = follow.json()
        # The conversation reached the model before the new question.
        assert [item.get("content") for item in sent[2]["input_items"][:3]] == [
            question, body["answer"], "και ο φορέας;"]
        assert followed["tools"][0]["name"] == "buyer_profile" and followed["tools"][0]["ok"], followed["tools"]
        assert followed["tables"][0]["rows"][0]["name"] in {f"{token} ΑΛΦΑ ΑΕ", f"{token} Beta Solutions"}
        assert followed["unverified_numbers"] == []
        # The buyer's figures over all fields, counted like the market answers: nine tenders,
        # the typed slip without its value, the amended contract at its new total.
        buyer_output = json.loads(next(item["output"] for item in sent[3]["input_items"]
                                       if item.get("type") == "function_call_output" and item["call_id"] == "c3"))
        assert {key: buyer_output["all_fields"][key] for key in ("tenders", "recorded_value", "winners")} == {
            "tenders": 9, "recorded_value": 248_500, "winners": 4}
        assert "buyers" not in buyer_output["all_fields"] and "buyers" not in buyer_output["in_our_field"]
        assert [column["key"] for column in followed["tables"][0]["columns"]][2] == "tenders_won"
        assert followed["tables"][0]["rows"][0]["tenders_won"] >= 1

        assert company.status_code == 200, company.text
        profiled = company.json()
        assert profiled["tools"][0]["name"] == "company_profile" and profiled["tools"][0]["ok"], profiled["tools"]
        company_output = json.loads(next(item["output"] for item in sent[5]["input_items"]
                                         if item.get("type") == "function_call_output" and item["call_id"] == "c4"))
        assert company_output["tenders_won"] == {"tenders": 4, "recorded_value": 34_500, "buyers": 1}
        assert company_output["top_buyers"] == [{"name": f"{token} Δήμος", "tenders": 4, "recorded_value": 34_500}]
        assert profiled["tables"][0]["rows"][0]["key"] == str(buyer)
        assert "999999" not in company.text and "999.999" not in company.text

        # The pages count the same way: nine tenders of the buyer, 248.500 €; ΑΛΦΑ's four for
        # 34.500 € (its payment order of 999.999 € is no contract; the typed slip has no value).
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            pages = {name: (await client.get(path, params=params)) for name, path, params in [
                ("buyer", f"/v1/buyers/{buyer}", None),
                ("buyer_suppliers", f"/v1/buyers/{buyer}/suppliers", None),
                ("buyer_intelligence", f"/v1/intelligence/buyers/{buyer}", None),
                ("company", f"/v1/companies/{alpha}", None),
                ("supplier_intelligence", f"/v1/intelligence/suppliers/{alpha}", None),
                ("competitor", f"/v1/competitors/{alpha}", None),
                ("discover", "/v1/competitors/discover", {"keywords": token, "taxonomy_match": "ANY", "limit": 10}),
            ]}
        for name, response in pages.items():
            assert response.status_code == 200, (name, response.text)
        pages = {name: response.json() for name, response in pages.items()}
        assert (pages["buyer"]["contract_count"], float(pages["buyer"]["total_contract_value"])) == (9, 248_500)
        listed = pages["buyer_suppliers"]
        assert listed["supplier_count"] == 4
        assert [(row["id"], row["contract_count"], float(row["value"])) for row in listed["suppliers"]] == [
            (str(beta), 4, 162_000), (str(outsider), 1, 50_000), (str(alpha), 4, 34_500), (str(person), 1, 2_000)]
        assert listed["suppliers"][0]["vat"] == afm_b
        intel = pages["buyer_intelligence"]
        assert (intel["identity"]["contract_count"], float(intel["identity"]["total_value"])) == (9, 248_500)
        assert [(row["year"], row["contract_count"], float(row["total_spend"])) for row in intel["spend_trends"]] == [
            (2022, 1, 30_000), (2023, 1, 0), (2024, 1, 1_000), (2025, 1, 60_000), (2026, 5, 157_500)]
        assert sum(row["tenders"] for row in intel["cpv_mix"]) == 9
        assert all("label" in row for row in intel["cpv_mix"])  # the group's Greek name, when the CPV list has it
        assert sum(float(row["value"] or 0) for row in intel["cpv_mix"]) == 248_500
        assert intel["top_suppliers"][0]["id"] == str(beta) and float(intel["top_suppliers"][0]["value"]) == 162_000
        assert (pages["company"]["contract_count"], float(pages["company"]["total_public_sector_value"])) == (
            4, 34_500)
        supplier = pages["supplier_intelligence"]
        assert (supplier["identity"]["contract_count"], float(supplier["identity"]["total_value"])) == (4, 34_500)
        assert sorted((row["contracts"], float(row["value"])) for row in supplier["market_activity"]) == [
            (2, 11_500), (2, 23_000)]
        profiled_page = pages["competitor"]
        assert (profiled_page["metrics"]["award_count"], float(profiled_page["metrics"]["recorded_value"]),
                profiled_page["metrics"]["buyer_count"]) == (4, 34_500, 1)
        assert [(item["key"], item["count"], float(item["recorded_value"])) for item in profiled_page["top_buyers"]] == [
            (str(buyer), 4, 34_500)]
        rivals = {item["company_id"]: item for item in pages["discover"]["competitors"]}
        assert (rivals[str(alpha)]["award_count"], float(rivals[str(alpha)]["recorded_value"])) == (4, 34_500)
        assert (rivals[str(beta)]["award_count"], float(rivals[str(beta)]["recorded_value"])) == (4, 162_000)
    finally:
        async with engine.begin() as conn:
            await conn.execute(act_links.delete().where(act_links.c.from_act_id.in_(acts)))
            for table in (act_parties, act_cpv_codes):
                await conn.execute(table.delete().where(table.c.act_id.in_(acts)))
            await conn.execute(procurement_acts.delete().where(procurement_acts.c.id.in_(acts)))
            await conn.execute(procurement_processes.delete().where(procurement_processes.c.id.in_(processes)))
            await conn.execute(entity_company_snapshots.delete().where(entity_company_snapshots.c.entity_id == beta))
            await conn.execute(entity_identifiers.delete().where(entity_identifiers.c.entity_id.in_([alpha, beta])))
            await conn.execute(entities.delete().where(
                entities.c.id.in_([buyer, alpha, beta, person, outsider, company_arm])))
            await conn.execute(sa.text("DELETE FROM cpv_codes WHERE code = ANY(:codes)"),
                               {"codes": [topic_code, loose_code, other_code, excluding_code]})
            await conn.execute(sa.delete(source_records).where(source_records.c.id == source_id))
        await engine.dispose()
