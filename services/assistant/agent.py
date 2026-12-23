"""The assistant: a model that answers by calling the app's own calculations.

Each turn sends the conversation and the tools; the model calls tools (the
calculations run here, each in its own savepoint), reads their results and
writes the answer. Numbers in the answer are checked against the results; one
rewrite is asked for when some are not there.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import httpx
from fastapi.encoders import jsonable_encoder

from services.assistant.context import Context, ToolRefusal
from services.assistant.numbers import unverified_numbers
from services.intelligence.llm import LlmConfig, respond, response_text

logger = logging.getLogger(__name__)

MAX_ROUNDS = 5
MAX_CALLS = 8
HISTORY_MESSAGES = 8
HISTORY_CHARS = 4000
MEMORY_ROWS = 10
TOOL_OUTPUT_CHARS = 14_000
MAX_OUTPUT_TOKENS = 3000


@dataclass
class ToolOutput:
    """What a tool gives the model (`data`) and what the user sees beside the answer."""

    data: dict[str, Any]
    table: dict[str, Any] | None = None
    map: list[dict[str, Any]] | None = None
    suggestions: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[Context, dict[str, Any]], Awaitable[ToolOutput]]

    def spec(self) -> dict[str, Any]:
        return {"type": "function", "name": self.name, "description": self.description,
                "parameters": self.parameters, "strict": True}


@dataclass
class Answer:
    text: str
    tools: list[dict[str, Any]] = field(default_factory=list)
    tables: list[dict[str, Any]] = field(default_factory=list)
    map: list[dict[str, Any]] | None = None
    suggestions: list[str] = field(default_factory=list)
    unverified: list[str] = field(default_factory=list)
    memory: str = ""
    rounds: int = 0
    skipped_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


TOO_MANY_CALLS = json.dumps(
    {"error": f"Έγιναν ήδη {MAX_CALLS} κλήσεις εργαλείων σε αυτή την απάντηση. Απάντησε με όσα έχεις "
              "και πες τι δεν ελέγχθηκε, ώστε ο χρήστης να το ζητήσει χωριστά."},
    ensure_ascii=False,
)


def history_items(history: list[dict[str, str]]) -> list[dict[str, Any]]:
    items = []
    for message in history[-HISTORY_MESSAGES:]:
        role = "assistant" if message.get("role") in {"assistant", "system"} else "user"
        text = str(message.get("text") or "").strip()
        if text:
            items.append({"role": role, "content": text[:HISTORY_CHARS]})
    return items


def memory_note(tables: list[dict[str, Any]]) -> str:
    """What the answer showed, with each row's id, for the client to send back with the
    answer: "αξίζει ο πρώτος;" then names a tender the model can look up exactly."""
    parts = []
    for table in tables[:3]:
        link = table.get("link") or {}
        keys = re.findall(r"\{(\w+)\}", str(link.get("href") or ""))
        label_key = link.get("key")
        if not keys or not label_key:
            continue
        rows = []
        for index, row in enumerate(table.get("rows", [])[:MEMORY_ROWS], start=1):
            identifier = row.get(keys[0])
            if identifier:
                rows.append(f"{index}) {row.get(label_key)} (id {identifier})")
        if rows:
            parts.append(f"«{table.get('title')}»: " + "; ".join(rows))
    return f"[Στοιχεία της απάντησης: {' | '.join(parts)}]" if parts else ""


def _encode(output: dict[str, Any]) -> str:
    text = json.dumps(jsonable_encoder(output), ensure_ascii=False, separators=(",", ":"))
    if len(text) > TOOL_OUTPUT_CHARS:
        text = text[:TOOL_OUTPUT_CHARS] + '…"}'
    return text


async def _call_tool(context: Context, tool: Tool, arguments: dict[str, Any]) -> ToolOutput:
    try:
        async with context.conn.begin_nested():
            return await tool.handler(context, arguments)
    except ToolRefusal as refusal:
        return ToolOutput(refusal.data)


def _usage(payload: dict[str, Any], answer: Answer) -> None:
    usage = payload.get("usage") or {}
    answer.input_tokens += int(usage.get("input_tokens") or 0)
    answer.output_tokens += int(usage.get("output_tokens") or 0)


async def run(
    http_client: httpx.AsyncClient,
    context: Context,
    *,
    question: str,
    history: list[dict[str, str]],
    tools: list[Tool],
    instructions: str,
    config: LlmConfig | None = None,
    reasoning_effort: str = "low",
) -> Answer | None:
    """The answer, or None when no model is configured."""
    by_name = {tool.name: tool for tool in tools}
    specs = [tool.spec() for tool in tools]
    items: list[dict[str, Any]] = [*history_items(history), {"role": "user", "content": question}]
    answer = Answer(text="")
    sources: list[Any] = [question, *[message.get("text", "") for message in history]]
    payload: dict[str, Any] | None = None
    for round_number in range(MAX_ROUNDS):
        last = round_number == MAX_ROUNDS - 1 or len(answer.tools) >= MAX_CALLS
        payload = await _respond(
            http_client, instructions=instructions, input_items=items, tools=specs, config=config,
            max_output_tokens=MAX_OUTPUT_TOKENS, reasoning_effort=reasoning_effort,
            tool_choice="none" if last else "auto",
        )
        if payload is None:
            return None
        _usage(payload, answer)
        answer.rounds = round_number + 1
        output = payload.get("output") or []
        items.extend(output)
        calls = [item for item in output if item.get("type") == "function_call"]
        if not calls:
            break
        for call in calls:
            if len(answer.tools) >= MAX_CALLS:
                # A fan-out (one call per rival, per year…) is slow and rarely needed: the
                # model answers with what it has and says what it left out.
                items.append({"type": "function_call_output", "call_id": call.get("call_id"),
                              "output": TOO_MANY_CALLS})
                answer.skipped_calls += 1
                continue
            started = time.monotonic()
            record: dict[str, Any] = {"name": call.get("name"), "arguments": call.get("arguments")}
            tool = by_name.get(str(call.get("name")))
            try:
                arguments = json.loads(call.get("arguments") or "{}")
                if tool is None:
                    raise ValueError(f"unknown tool {call.get('name')}")
                result = await _call_tool(context, tool, arguments)
                encoded = _encode(result.data)
                record["ok"] = True
                if result.table and result.table.get("rows"):
                    answer.tables.append(result.table)
                if result.map:
                    answer.map = result.map
                answer.suggestions.extend(result.suggestions)
                sources.append(result.data)
            except Exception as exc:  # noqa: BLE001 - the model is told and answers without it
                logger.warning("assistant tool %s failed", call.get("name"), exc_info=True)
                encoded = json.dumps({"error": "Το εργαλείο απέτυχε ή άργησε πολύ· απάντησε χωρίς αυτό "
                                               "και πες ότι αυτό το κομμάτι δεν είναι διαθέσιμο τώρα."},
                                     ensure_ascii=False)
                record["ok"] = False
                record["error"] = type(exc).__name__
            record["seconds"] = round(time.monotonic() - started, 2)
            answer.tools.append(record)
            items.append({"type": "function_call_output", "call_id": call.get("call_id"), "output": encoded})
    answer.text = _text(payload)
    missing = unverified_numbers(answer.text, sources)
    if missing:
        items.append({
            "role": "developer",
            "content": (
                "Αυτοί οι αριθμοί της απάντησής σου δεν υπάρχουν στα αποτελέσματα των εργαλείων: "
                + ", ".join(missing)
                + ". Γράψε ξανά την απάντηση χρησιμοποιώντας μόνο αριθμούς που υπάρχουν εκεί, "
                "χωρίς να υπολογίζεις νέους."
            ),
        })
        retry = await _respond(
            http_client, instructions=instructions, input_items=items, tools=specs, config=config,
            max_output_tokens=MAX_OUTPUT_TOKENS, reasoning_effort=reasoning_effort, tool_choice="none",
        )
        if retry is not None:
            _usage(retry, answer)
            rewritten = _text(retry)
            if rewritten:
                answer.text = rewritten
                missing = unverified_numbers(rewritten, sources)
    answer.unverified = missing
    answer.suggestions = list(dict.fromkeys(answer.suggestions))[:4]
    answer.memory = memory_note(answer.tables)
    return answer


async def _respond(http_client: httpx.AsyncClient, **kwargs: Any) -> dict[str, Any] | None:
    """A model turn, or None when there is no model or it fails (the caller says so)."""
    try:
        return await respond(http_client, **kwargs)
    except (httpx.HTTPError, ValueError):
        logger.warning("assistant model turn failed", exc_info=True)
        return None


def _text(payload: dict[str, Any] | None) -> str:
    if not payload:
        return ""
    try:
        return response_text(payload)
    except ValueError:
        return ""
