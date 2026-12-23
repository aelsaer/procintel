"""Ask the analytics assistant the question set in tests/assistant_eval/questions.json
and score each answer: the expected tool was called (with the expected arguments),
no tool failed, every number in the answer came from a tool, and questions that
should not be answered from the data were not.

Read-only on the database; it uses the configured AI model (PROCINTEL_LLM_*),
so a full run costs model tokens (about 100 questions, 1-2 model turns each).

    python scripts/assistant_eval.py --database-url postgresql://... --out eval.json
    python scripts/assistant_eval.py --only sup-01,open-conv-01
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from apps.api.assistant_tools import build_tools, instructions, today  # noqa: E402
from services.assistant.agent import run  # noqa: E402
from services.assistant.context import Context, PageFilters, load_regions, load_workspace  # noqa: E402

QUESTIONS = Path(__file__).resolve().parents[1] / "tests" / "assistant_eval" / "questions.json"
DEV_TENANT = "00000000-0000-0000-0000-000000000101"


def _arguments(record: dict[str, Any]) -> dict[str, Any]:
    try:
        return json.loads(record.get("arguments") or "{}")
    except ValueError:
        return {}


def _argument_matches(expected: Any, actual: Any) -> bool:
    if isinstance(expected, str) and isinstance(actual, str):
        return actual.upper().startswith(expected.upper())
    return expected == actual


def score_turn(expect: dict[str, Any], answer: Any) -> dict[str, Any]:
    """Checks for one turn; `answer` is the agent's Answer (or None)."""
    if answer is None:
        return {"answered": False, "routing": False, "arguments": False, "tools_ok": False, "grounded": False}
    called = [tool["name"] for tool in answer.tools]
    wanted = expect.get("tools", [])
    if not called:
        # Answering without the data is right only where no tool is needed (or one is optional).
        routing = not wanted or bool(expect.get("optional"))
    else:
        routing = any(name in wanted for name in called)
    arguments = True
    for key, value in (expect.get("args") or {}).items():
        arguments = arguments and any(
            _argument_matches(value, _arguments(tool).get(key)) for tool in answer.tools if tool["name"] in wanted
        )
    return {
        "answered": bool(answer.text.strip()),
        "routing": routing,
        "arguments": arguments,
        "tools_ok": all(tool.get("ok") for tool in answer.tools),
        "grounded": not answer.unverified,
    }


async def ask(engine, client, tenant: uuid.UUID, question: str, history: list[dict[str, str]],
              page: PageFilters, timeout: str):
    async with engine.connect() as conn:
        async with conn.begin():
            await conn.execute(sa.text(f"SET LOCAL statement_timeout = '{timeout}'"))
            context = Context(conn=conn, workspace=await load_workspace(conn, tenant), page=page, today=today(),
                              regions=await load_regions(conn))
            return await run(client, context, question=question, history=history, tools=build_tools(),
                             instructions=instructions(context))


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--tenant", default=DEV_TENANT)
    parser.add_argument("--only", help="comma-separated question ids")
    parser.add_argument("--date-from", help="the page's period, as the chat would send it (YYYY-MM-DD)")
    parser.add_argument("--date-to")
    parser.add_argument("--timeout", default="120s", help="statement timeout per calculation")
    parser.add_argument("--out", default="assistant-eval.json")
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url or DATABASE_URL is required")
    items = json.loads(QUESTIONS.read_text(encoding="utf-8"))
    if args.only:
        wanted = set(args.only.split(","))
        items = [item for item in items if item["id"] in wanted]
    page = PageFilters(
        date_from=dt.date.fromisoformat(args.date_from) if args.date_from else None,
        date_to=dt.date.fromisoformat(args.date_to) if args.date_to else None,
    )
    url = args.database_url.replace("postgresql://", "postgresql+asyncpg://", 1)
    engine = create_async_engine(url, connect_args={"server_settings": {"default_transaction_read_only": "on"}})
    results = []
    async with httpx.AsyncClient(timeout=120) as client:
        for item in items:
            history: list[dict[str, str]] = []
            for turn, question in enumerate(item["turns"]):
                expect = item["expect"][min(turn, len(item["expect"]) - 1)]
                started = time.monotonic()
                try:
                    answer = await ask(engine, client, uuid.UUID(args.tenant), question, history, page, args.timeout)
                    error = None
                except Exception as exc:  # noqa: BLE001 - recorded and scored as a failure
                    answer, error = None, f"{type(exc).__name__}: {exc}"
                seconds = round(time.monotonic() - started, 1)
                checks = score_turn(expect, answer)
                result = {
                    "id": item["id"], "turn": turn, "kind": item["kind"], "question": question,
                    "note": item.get("note"), "seconds": seconds, "checks": checks,
                    "passed": all(checks.values()), "error": error,
                    "answer": answer.text if answer else None,
                    "tools": answer.tools if answer else [],
                    "tables": [table["title"] for table in answer.tables] if answer else [],
                    "unverified": answer.unverified if answer else [],
                    "tokens": [answer.input_tokens, answer.output_tokens] if answer else None,
                }
                results.append(result)
                mark = "PASS" if result["passed"] else "FAIL " + ",".join(k for k, v in checks.items() if not v)
                called = ",".join(tool["name"] for tool in result["tools"]) or "-"
                print(f"{item['id']:<14} t{turn} {seconds:>6}s {mark:<28} tools={called}", flush=True)
                if answer:
                    # As the web chat sends it: the answer, then the ids of the rows it showed.
                    shown = f"{answer.text}\n{answer.memory}" if answer.memory else answer.text
                    history += [{"role": "user", "text": question}, {"role": "assistant", "text": shown}]
    await engine.dispose()
    Path(args.out).write_text(json.dumps(results, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    total = len(results)
    summary = {check: sum(result["checks"][check] for result in results) for check in results[0]["checks"]} if results else {}
    passed = sum(result["passed"] for result in results)
    print(f"\n{passed}/{total} turns passed every check; " + ", ".join(f"{k} {v}/{total}" for k, v in summary.items()))
    slow = sorted(results, key=lambda result: -result["seconds"])[:5]
    print("slowest:", ", ".join(f"{result['id']} t{result['turn']} {result['seconds']}s" for result in slow))
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
