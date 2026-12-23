"""The analytics assistant without a database or a model: the number check,
the tool loop with a scripted model, and the tools' definitions."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest

from apps.api import assistant_tools
from apps.api.routers import intelligence
from services.assistant import agent
from services.assistant.agent import Tool, ToolOutput
from services.assistant.context import Context, PageFilters, ToolRefusal, Workspace, period_label
from services.assistant.numbers import unverified_numbers

# --- the number check -----------------------------------------------------------------


def test_rounded_and_scaled_numbers_pass():
    sources = [{"recorded_value": 32_405_153.0, "median_value": 27_215, "share": 0.063, "tenders": 266}]
    answer = "Η αξία ήταν 32,4 εκ. € και η διάμεση τιμή 27,2 χιλ. € (27.215 €), 6,3% τροποποιήθηκαν, 266 διαγωνισμοί."
    assert unverified_numbers(answer, sources) == []


def test_invented_numbers_are_caught():
    sources = [{"tenders": 266, "recorded_value": 26_590_321.91}]
    assert unverified_numbers("Πήρε 270 διαγωνισμούς αξίας 30 εκ. €.", sources) == ["270", "30 εκ."]


def test_identifiers_must_match_exactly_and_keep_leading_zeros():
    sources = [{"afm": "094434127", "cpv": "72000000"}]
    assert unverified_numbers("ΑΦΜ 094434127, CPV 72000000", sources) == []
    assert unverified_numbers("ΑΦΜ 094434128", sources) == ["094434128"]


def test_dates_years_list_markers_and_small_counts_pass():
    answer = "1) Από 1/1/2025 έως 2026-12-31, το 2024 και 3 φορείς.\n2) Δεύτερο"
    assert unverified_numbers(answer, []) == []


def test_numbers_the_user_wrote_count_as_sources():
    assert unverified_numbers("Για προϋπολογισμό 150.000 € ...", ["έχω 150.000 € προϋπολογισμό"]) == []


def test_period_label():
    assert period_label(dt.date(2025, 1, 1), dt.date(2025, 12, 31)) == "από 1/1/2025 έως 31/12/2025"
    assert period_label(None, None) == "όλο το ιστορικό"


# --- the tool loop -----------------------------------------------------------------------


class FakeConn:
    def __init__(self) -> None:
        self.savepoints = 0

    @asynccontextmanager
    async def begin_nested(self):
        self.savepoints += 1
        yield


def _context() -> Context:
    return Context(conn=FakeConn(), workspace=Workspace(tenant_id=uuid.uuid4(), company_name="ΔΟΚΙΜΗ ΑΕ"),
                   page=PageFilters(), today=dt.date(2026, 12, 23), regions=[])


def _call(name: str, arguments: dict[str, Any], call_id: str = "c1") -> dict[str, Any]:
    return {"type": "function_call", "call_id": call_id, "name": name, "arguments": json.dumps(arguments)}


def _message(text: str) -> dict[str, Any]:
    return {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}


class ScriptedModel:
    """Answers each turn from a list and keeps what it was sent."""

    def __init__(self, *turns: list[dict[str, Any]] | Exception | None) -> None:
        self.turns = list(turns)
        self.sent: list[dict[str, Any]] = []

    async def __call__(self, _client, **kwargs):
        self.sent.append({**kwargs, "input_items": list(kwargs["input_items"])})
        turn = self.turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        if turn is None:
            return None
        return {"output": turn, "usage": {"input_tokens": 100, "output_tokens": 10}}


def _tools(seen: list[dict[str, Any]]) -> list[Tool]:
    async def suppliers(_context, args):
        seen.append(args)
        return ToolOutput(
            data={"rows": [{"name": "ΑΛΦΑ ΑΕ", "afm": "094000000", "tenders_won": 12, "recorded_value": 1_234_567.0}]},
            table={"title": "Ανάδοχοι", "columns": [], "rows": [{"name": "ΑΛΦΑ ΑΕ"}]},
            suggestions=["Σε αξία;", "Και σε όλο το ιστορικό;"],
        )

    async def broken(_context, _args):
        raise RuntimeError("statement timeout")

    async def asks(_context, _args):
        raise ToolRefusal({"topic_not_understood": "περιέγραψέ το αλλιώς"})

    schema = {"type": "object", "additionalProperties": False, "required": [], "properties": {}}
    return [Tool("top_suppliers", "x", schema, suppliers), Tool("regions", "x", schema, broken),
            Tool("market_summary", "x", schema, asks)]


async def test_tool_results_reach_the_model_and_the_user(monkeypatch):
    model = ScriptedModel(
        [{"type": "reasoning", "id": "r1"}, _call("top_suppliers", {"topic": "λογισμικό"})],
        [_message("Πρώτη η ΑΛΦΑ ΑΕ με 12 διαγωνισμούς και 1,2 εκ. €.")],
    )
    monkeypatch.setattr(agent, "respond", model)
    seen: list[dict[str, Any]] = []
    context = _context()
    answer = await agent.run(httpx.AsyncClient(), context, question="ποιοι κερδίζουν;",
                             history=[{"role": "user", "text": "γεια"}, {"role": "assistant", "text": "γεια σου"}],
                             tools=_tools(seen), instructions="οδηγίες")
    assert answer is not None
    assert answer.text == "Πρώτη η ΑΛΦΑ ΑΕ με 12 διαγωνισμούς και 1,2 εκ. €."
    assert seen == [{"topic": "λογισμικό"}] and context.conn.savepoints == 1
    assert [tool["name"] for tool in answer.tools] == ["top_suppliers"] and answer.tools[0]["ok"]
    assert answer.tables[0]["title"] == "Ανάδοχοι" and answer.suggestions == ["Σε αξία;", "Και σε όλο το ιστορικό;"]
    assert answer.unverified == [] and answer.rounds == 2 and answer.input_tokens == 200
    first, second = model.sent
    # The conversation goes first, then the question; the second turn carries the model's own
    # output (reasoning included) and the tool's result.
    assert first["input_items"][:3] == [{"role": "user", "content": "γεια"},
                                        {"role": "assistant", "content": "γεια σου"},
                                        {"role": "user", "content": "ποιοι κερδίζουν;"}]
    assert {"type": "reasoning", "id": "r1"} in second["input_items"]
    output = next(item for item in second["input_items"] if item.get("type") == "function_call_output")
    assert output["call_id"] == "c1" and json.loads(output["output"])["rows"][0]["tenders_won"] == 12


async def test_a_number_not_in_the_results_gets_one_rewrite(monkeypatch):
    model = ScriptedModel(
        [_call("top_suppliers", {})],
        [_message("Η ΑΛΦΑ ΑΕ πήρε 15 διαγωνισμούς.")],
        [_message("Η ΑΛΦΑ ΑΕ πήρε 12 διαγωνισμούς.")],
    )
    monkeypatch.setattr(agent, "respond", model)
    answer = await agent.run(httpx.AsyncClient(), _context(), question="q", history=[], tools=_tools([]),
                             instructions="i")
    assert answer.text == "Η ΑΛΦΑ ΑΕ πήρε 12 διαγωνισμούς." and answer.unverified == []
    rewrite = model.sent[-1]
    assert rewrite["tool_choice"] == "none"
    assert "15" in rewrite["input_items"][-1]["content"] and rewrite["input_items"][-1]["role"] == "developer"


async def test_a_failed_tool_is_told_to_the_model_and_a_refusal_is_passed_on(monkeypatch):
    model = ScriptedModel(
        [_call("regions", {}, "c1"), _call("market_summary", {}, "c2"), _call("nope", {}, "c3")],
        [_message("Δεν είναι διαθέσιμο τώρα.")],
    )
    monkeypatch.setattr(agent, "respond", model)
    answer = await agent.run(httpx.AsyncClient(), _context(), question="q", history=[], tools=_tools([]),
                             instructions="i")
    outputs = {item["call_id"]: json.loads(item["output"]) for item in model.sent[1]["input_items"]
               if item.get("type") == "function_call_output"}
    assert "error" in outputs["c1"] and "error" in outputs["c3"]
    assert outputs["c2"] == {"topic_not_understood": "περιέγραψέ το αλλιώς"}
    assert [(tool["name"], tool["ok"]) for tool in answer.tools] == [
        ("regions", False), ("market_summary", True), ("nope", False)]
    assert answer.tables == []


async def test_the_last_round_may_not_call_tools(monkeypatch):
    turns = [[_call("top_suppliers", {}, f"c{index}")] for index in range(agent.MAX_ROUNDS - 1)]
    model = ScriptedModel(*turns, [_message("Τέλος.")])
    monkeypatch.setattr(agent, "respond", model)
    answer = await agent.run(httpx.AsyncClient(), _context(), question="q", history=[], tools=_tools([]),
                             instructions="i")
    assert answer.text == "Τέλος." and answer.rounds == agent.MAX_ROUNDS
    assert [sent["tool_choice"] for sent in model.sent] == ["auto"] * (agent.MAX_ROUNDS - 1) + ["none"]
    assert len(answer.suggestions) <= 4


async def test_a_fan_out_stops_at_the_call_cap(monkeypatch):
    fan_out = [_call("top_suppliers", {"topic": f"θέμα {index}"}, f"c{index}") for index in range(agent.MAX_CALLS + 3)]
    model = ScriptedModel(fan_out, [_message("Έλεγξα τα πρώτα.")])
    monkeypatch.setattr(agent, "respond", model)
    seen: list[dict[str, Any]] = []
    answer = await agent.run(httpx.AsyncClient(), _context(), question="q", history=[], tools=_tools(seen),
                             instructions="i")
    assert len(seen) == agent.MAX_CALLS and len(answer.tools) == agent.MAX_CALLS and answer.skipped_calls == 3
    outputs = [item for item in model.sent[1]["input_items"] if item.get("type") == "function_call_output"]
    # Every call gets an answer (the API refuses a call without one); the extra ones say why.
    assert len(outputs) == agent.MAX_CALLS + 3
    assert outputs[-1]["output"] == agent.TOO_MANY_CALLS
    # The turn after the cap may not call tools again.
    assert model.sent[1]["tool_choice"] == "none" and answer.text == "Έλεγξα τα πρώτα."


@pytest.mark.parametrize("turn", [None, httpx.ConnectTimeout("slow"), ValueError("bad json")])
async def test_no_model_or_a_failing_model_gives_none(monkeypatch, turn):
    monkeypatch.setattr(agent, "respond", ScriptedModel(turn))
    assert await agent.run(httpx.AsyncClient(), _context(), question="q", history=[], tools=[],
                           instructions="i") is None


def test_history_keeps_the_last_messages_and_two_roles():
    history = [{"role": "system" if index % 2 else "user", "text": f"μήνυμα {index}"} for index in range(12)]
    items = agent.history_items(history + [{"role": "user", "text": "  "}, {"role": "user", "text": "x" * 5000}])
    assert len(items) == agent.HISTORY_MESSAGES - 1  # the empty one is dropped
    assert {item["role"] for item in items} == {"user", "assistant"}
    assert len(items[-1]["content"]) == agent.HISTORY_CHARS


# --- the tools as the model sees them ----------------------------------------------------


def _check_strict(schema: dict[str, Any], where: str) -> None:
    if schema.get("type") == "object" or "properties" in schema:
        assert schema.get("additionalProperties") is False, where
        assert sorted(schema.get("required", [])) == sorted(schema.get("properties", {})), where
        for name, inner in schema.get("properties", {}).items():
            _check_strict(inner, f"{where}.{name}")


def test_every_tool_schema_is_strict_and_named_once():
    tools = assistant_tools.build_tools()
    names = [tool.name for tool in tools]
    assert len(names) == len(set(names)) and len(names) >= 13
    for tool in tools:
        spec = tool.spec()
        assert spec["strict"] is True and spec["type"] == "function" and spec["description"]
        _check_strict(spec["parameters"], tool.name)


def test_the_comparison_means_all_work_when_no_subject_is_given():
    tools = {tool.name: tool for tool in assistant_tools.build_tools()}
    compare = tools["compare_companies"].parameters["properties"]
    assert compare["companies"] == {"type": "array", "items": {"type": "string"},
                                    "description": compare["companies"]["description"]}
    assert compare["topic"]["description"].endswith("null = all their work, in every field.")
    assert tools["top_suppliers"].parameters["properties"]["topic"]["description"].endswith(
        "null = the workspace's own field (its profile CPV codes).")
    assert tools["price_check"].parameters["required"] == ["tender"]


def test_instructions_carry_the_workspace_and_the_rules():
    context = Context(
        conn=FakeConn(),
        workspace=Workspace(tenant_id=uuid.uuid4(), company_name="ΔΟΚΙΜΗ ΑΕ", company_afm="094000000",
                            cpv_prefixes=("72", "48")),
        page=PageFilters(date_from=dt.date(2026, 12, 1), date_to=dt.date(2026, 12, 31)),
        today=dt.date(2026, 12, 23), regions=[{"code": "EL43", "name": "Κρήτη"}],
    )
    text = assistant_tools.instructions(context)
    for expected in ("ΔΟΚΙΜΗ ΑΕ", "094000000", "72, 48", "2026-12-23", "2026-12-01 έως 2026-12-31", "EL43 Κρήτη",
                     "coming_up", "markdown", "price_check", "compare_companies"):
        assert expected in text


def test_page_filters_from_the_request():
    body = intelligence.AssistantRequest(
        question="ποιοι;", cpv_prefix="72000000-5", cpv_prefixes=["72000000", "48"], keywords=["erp", " ", "erp"],
        municipality="  Χανιά ", history=[{"role": "user", "text": "πριν"}],
    )
    page = intelligence._page_filters(body)
    assert page.cpv_prefixes == ("72000000", "48") and page.keywords == ("erp",) and page.municipality == "Χανιά"
    with pytest.raises(ValueError):
        intelligence.AssistantRequest(question="ποιοι;", history=[{"role": "system", "text": "x"}])


def test_region_names_with_latin_look_alikes_become_greek():
    from services.assistant.context import greek_name

    assert greek_name("Aττική") == "Αττική" and greek_name("Aνατολική Μακεδονία, Θράκη").startswith("Α")
    assert greek_name("Κρήτη") == "Κρήτη" and greek_name("EL30 Test") == "EL30 Test"


def test_times_are_not_numbers_to_check():
    assert unverified_numbers("Λήγει 31/12/2026 15:00 ή στις 9:30.", []) == []


def test_memory_note_lists_shown_rows_with_their_ids():
    tables = [
        {"title": "Ανοιχτοί", "link": {"key": "title", "href": "/processes/{process_id}"},
         "rows": [{"title": "Δίκτυο", "process_id": "p1"}, {"title": "Χωρίς id", "process_id": None}]},
        {"title": "Αγορά ανά έτος", "rows": [{"year": 2025}]},  # no links: nothing to point at
    ]
    assert agent.memory_note(tables) == "[Στοιχεία της απάντησης: «Ανοιχτοί»: 1) Δίκτυο (id p1)]"
    assert agent.memory_note([]) == ""


@pytest.mark.parametrize(("candidates", "chosen"), [
    # The name itself.
    ([{"id": "a", "closeness": 1.0, "exactness": 1.0, "activity": 3},
      {"id": "b", "closeness": 1.0, "exactness": 0.2, "activity": 900}], "a"),
    # A duplicate with 7 records against the company with 2,151.
    ([{"id": "dup", "closeness": 1.0, "exactness": 0.38, "activity": 7},
      {"id": "real", "closeness": 1.0, "exactness": 0.18, "activity": 2151},
      {"id": "far", "closeness": 0.67, "exactness": 0.57, "activity": 283}], "real"),
    # Two equally likely: ask.
    ([{"id": "x", "closeness": 1.0, "exactness": 0.5, "activity": 40},
      {"id": "y", "closeness": 1.0, "exactness": 0.5, "activity": 30}], None),
    # Only one close enough.
    ([{"id": "x", "closeness": 1.0, "exactness": 0.5, "activity": 2},
      {"id": "y", "closeness": 0.6, "exactness": 0.5, "activity": 900}], "x"),
])
async def test_choosing_the_buyer_or_company_meant(monkeypatch, candidates, chosen):
    async def found(_conn, _value, *, kind):
        return candidates

    monkeypatch.setattr(assistant_tools.queries, "find_entities", found)
    picked, _ = await assistant_tools._one(_context(), "όνομα", "COMPANY")
    assert (picked or {}).get("id") == chosen
