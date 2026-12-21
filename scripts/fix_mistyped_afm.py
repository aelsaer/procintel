"""Merge companies recorded under a mistyped ΑΦΜ into the company they are.

Only the suggestions `merge_rule` marks safe are merged (a one-keystroke ΑΦΜ
with a matching name, or the very same registered company name); see
services/entity_resolution/mistyped_afm.py. Every merge is logged in
entity_merge_log with the rows it moved, and can be undone from the entity
review screen or with `--undo-all`.

    DATABASE_URL=postgresql://... python scripts/fix_mistyped_afm.py PLAN.csv            # dry run
    DATABASE_URL=postgresql://... python scripts/fix_mistyped_afm.py PLAN.csv --apply    # merge
    DATABASE_URL=postgresql://... python scripts/fix_mistyped_afm.py PLAN.csv --undo-all # undo this script's merges
    DATABASE_URL=postgresql://... python scripts/fix_mistyped_afm.py PLAN.csv --sweep    # records that arrived meanwhile

The plan CSV lists every company considered, the rule that applies or why it
stays apart. Running it again merges only what is still unmerged.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import os
import sys
from collections import Counter

import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from services.entity_resolution.merge import (  # noqa: E402
    MergeError, merge_entities, move_leftovers, undo_merge,
)
from services.entity_resolution.mistyped_afm import Suggestion, find_suggestions, merge_rule  # noqa: E402

PERFORMED_BY = "scripts/fix_mistyped_afm.py"
# Small transactions: the daily collector may be writing to the same companies.
BATCH = 25
RETRIES = 6
RETRY_SQLSTATES = {"40P01", "40001"}  # deadlock, serialization failure


async def _in_batches(engine, items, work) -> Counter:
    """Runs `work(conn, item) -> Counter` for each item, a batch per
    transaction. A batch that loses a deadlock is rolled back and run again."""
    done = Counter()
    for start in range(0, len(items), BATCH):
        batch = items[start:start + BATCH]
        for attempt in range(1, RETRIES + 1):
            counts = Counter()
            try:
                async with engine.begin() as conn:
                    for item in batch:
                        counts += await work(conn, item)
            except DBAPIError as exc:
                if getattr(exc.orig, "sqlstate", None) not in RETRY_SQLSTATES or attempt == RETRIES:
                    raise
                done["batches retried"] += 1
                await asyncio.sleep(2 * attempt)
                continue
            done += counts
            break
        print(f"{min(start + BATCH, len(items))} of {len(items)}", flush=True)
    return done


def _async_url(url: str) -> str:
    return "postgresql+asyncpg://" + url.split("://", 1)[1] if url.startswith("postgresql://") else url


def _plan_row(item: Suggestion, rule: str | None) -> dict[str, object]:
    suspect, best = item.suspect, item.best
    return {
        "action": f"merge ({rule})" if rule else "keep apart",
        "suggestion": item.verdict,
        "problem": item.problem,
        "company_as_recorded": suspect.name,
        "afm_as_recorded": suspect.afm_raw,
        "awards_and_contracts": suspect.awards,
        "contract_value_eur": f"{suspect.contract_value:.2f}",
        "payments": suspect.payments,
        "merged_into": best.name if best else "",
        "merged_into_afm": best.afm if best else "",
        "how_found": item.how or "",
        "merged_into_has_gemi": ("yes" if best.has_gemi else "no") if best else "",
        "other_possible": "; ".join(f"{company.afm} {company.name} ({how})" for company, how in item.others),
        "entity_id": str(suspect.entity_id),
        "merged_into_entity_id": str(best.entity_id) if best else "",
    }


async def plan_and_apply(database_url: str, plan_path: str, *, apply: bool) -> Counter:
    engine = create_async_engine(_async_url(database_url), connect_args={"server_settings": {"jit": "off"}})
    try:
        async with engine.connect() as conn:
            suggestions = await find_suggestions(conn)
        planned = [(item, merge_rule(item)) for item in suggestions]
        with open(plan_path, "w", encoding="utf-8-sig", newline="") as handle:
            rows = [_plan_row(item, rule) for item, rule in planned]
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]) if rows else ["action"])
            writer.writeheader()
            writer.writerows(rows)
        counts = Counter(rule or "keep apart" for _, rule in planned)
        if not apply:
            return counts
        merges = [(item, rule) for item, rule in planned if rule]

        async def merge_one(conn, entry) -> Counter:
            item, rule = entry
            result = Counter()
            try:
                _, moved = await merge_entities(
                    conn, merged_id=item.suspect.entity_id, surviving_id=item.best.entity_id,
                    reason=f"Mistyped ΑΦΜ {item.suspect.afm_raw.strip()}: {rule}",
                    evidence={
                        "rule": rule, "afm_as_recorded": item.suspect.afm_raw, "afm": item.best.afm,
                        "how_found": item.how, "suggestion": item.verdict, "problem": item.problem,
                        "name_as_recorded": item.suspect.name, "name": item.best.name,
                    },
                    performed_by=PERFORMED_BY,
                )
            except MergeError as exc:
                result[f"skipped: {exc}"] += 1
                return result
            result[f"merged ({rule})"] += 1
            for table, count in moved.items():
                result[f"rows moved: {table}"] += count
            return result

        done = await _in_batches(engine, merges, merge_one)
        return counts + done
    finally:
        await engine.dispose()


async def undo_all(database_url: str) -> Counter:
    engine = create_async_engine(_async_url(database_url))
    try:
        async with engine.connect() as conn:
            ids = list((await conn.execute(sa.text(
                "SELECT id FROM entity_merge_log WHERE performed_by = :by AND reverted_at IS NULL ORDER BY performed_at DESC"
            ), {"by": PERFORMED_BY})).scalars())

        async def undo_one(conn, merge_id) -> Counter:
            await undo_merge(conn, merge_id, reverted_by=PERFORMED_BY)
            return Counter(undone=1)

        return await _in_batches(engine, ids, undo_one)
    finally:
        await engine.dispose()


async def sweep(database_url: str) -> Counter:
    """Moves records that reached a duplicate after this script merged it."""
    engine = create_async_engine(_async_url(database_url))
    try:
        async with engine.connect() as conn:
            ids = list((await conn.execute(sa.text(
                "SELECT id FROM entity_merge_log WHERE performed_by = :by AND reverted_at IS NULL ORDER BY performed_at"
            ), {"by": PERFORMED_BY})).scalars())

        async def sweep_one(conn, merge_id) -> Counter:
            moved = await move_leftovers(conn, merge_id)
            return Counter({f"rows moved: {table}": count for table, count in moved.items()}) + Counter(checked=1)

        return await _in_batches(engine, ids, sweep_one)
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("plan", help="CSV file to write the plan to")
    parser.add_argument("--apply", action="store_true", help="merge; without it nothing changes")
    parser.add_argument("--undo-all", action="store_true", help="undo every merge this script made")
    parser.add_argument("--sweep", action="store_true",
                        help="move records that reached a merged duplicate after its merge")
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url or $DATABASE_URL is required")
    if args.undo_all:
        result = asyncio.run(undo_all(args.database_url))
    elif args.sweep:
        result = asyncio.run(sweep(args.database_url))
    else:
        result = asyncio.run(plan_and_apply(args.database_url, args.plan, apply=args.apply))
    for key, value in sorted(result.items()):
        print(f"{key}: {value}")


if __name__ == "__main__":
    main()
