#!/usr/bin/env python3
"""Re-apply stored ΚΗΜΔΗΣ raw records with the current normaliser.

Records ingested by older code lack fields the current normaliser extracts:
suppliers from ``contractingDataDetails.contractingMembersDataList``, CPV codes,
bid counts and Διαύγεια references. This command reads each record's stored
raw payload (no provider calls) and passes it through the normal ``upsert_act``
path, which rewrites the act's fields, CPV codes, locations and buyer/supplier
links. It does not change process grouping and fires no alerts.

By default it selects current award and contract acts that have no supplier.
``--all`` selects every current ΚΗΜΔΗΣ act with a stored payload. Each act runs
in its own savepoint, so one malformed payload is reported and skipped.

Payloads written by host-side runs are stored as relative ``raw/...`` paths;
container runs wrote absolute ``/var/lib/procintel/raw/...`` paths. Pass every
root that may hold them with ``--payload-root`` (relative paths are resolved
against each root's parent, absolute paths are tried as-is first).

Examples:
    python scripts/reprocess_khmdhs_raw.py --dry-run
    python scripts/reprocess_khmdhs_raw.py --payload-root ./raw --limit 1000
    python scripts/reprocess_khmdhs_raw.py --all --resource notice --batch-size 500
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from packages.domain.tables import act_parties, procurement_acts, source_records  # noqa: E402
from services.ingestion.connectors.khmdhs.client import ALL_RESOURCES  # noqa: E402
from services.ingestion.connectors.khmdhs.db_writer import upsert_act  # noqa: E402
from services.ingestion.connectors.khmdhs.normalize import normalize_khmdhs_record  # noqa: E402

DEFAULT_RESOURCES = ("auction", "contract")


@dataclass
class ReprocessTotals:
    selected: int = 0
    reprocessed: int = 0
    now_with_supplier: int = 0
    source_has_no_supplier: int = 0
    payload_missing: int = 0
    failed: int = 0
    failures: list[str] = field(default_factory=list)

    def line(self) -> str:
        return (
            f"selected={self.selected} reprocessed={self.reprocessed} "
            f"now_with_supplier={self.now_with_supplier} "
            f"source_has_no_supplier={self.source_has_no_supplier} "
            f"payload_missing={self.payload_missing} failed={self.failed}"
        )


def _to_asyncpg_url(database_url: str) -> str:
    if database_url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + database_url[len("postgresql://") :]
    return database_url


def resolve_payload_path(payload_uri: str, roots: list[Path]) -> Path | None:
    """Find a stored payload on disk; ``None`` for object-store or missing files."""
    if not payload_uri or ("://" in payload_uri and not payload_uri.startswith("file://")):
        return None
    path = Path(payload_uri.removeprefix("file://"))
    candidates: list[Path] = []
    if path.is_absolute():
        candidates.append(path)
        # An absolute container path can also exist under a mounted root.
        for root in roots:
            parts = path.parts
            if root.name in parts:
                candidates.append(root.joinpath(*parts[parts.index(root.name) + 1 :]))
    else:
        for root in roots:
            # "raw/khmdhs/..." stored relative to the project; the root is ".../raw".
            if path.parts and path.parts[0] == root.name:
                candidates.append(root.parent / path)
            candidates.append(root / path)
        candidates.append(PROJECT_ROOT / path)
    return next((candidate for candidate in candidates if candidate.is_file()), None)


def build_selection(*, resources: list[str], all_acts: bool, after_id, batch_size: int):
    supplier_exists = sa.exists(
        sa.select(act_parties.c.id).where(
            act_parties.c.act_id == procurement_acts.c.id,
            act_parties.c.party_role.in_(("SUPPLIER", "CONTRACTOR")),
        )
    )
    query = (
        sa.select(
            procurement_acts.c.id,
            procurement_acts.c.source_record_id,
            source_records.c.resource_type,
            source_records.c.payload_uri,
        )
        .select_from(
            procurement_acts.join(source_records, source_records.c.id == procurement_acts.c.source_record_id)
        )
        .where(
            procurement_acts.c.is_current.is_(True),
            source_records.c.source_system == "KHMDHS",
            source_records.c.resource_type.in_(resources),
        )
        .order_by(procurement_acts.c.id)
        .limit(batch_size)
    )
    if not all_acts:
        query = query.where(~supplier_exists)
    if after_id is not None:
        query = query.where(procurement_acts.c.id > after_id)
    return query


async def _reprocess_one(conn: AsyncConnection, row, roots: list[Path], totals: ReprocessTotals, dry_run: bool) -> None:
    path = resolve_payload_path(row.payload_uri, roots)
    if path is None:
        totals.payload_missing += 1
        return
    payload = json.loads(path.read_text(encoding="utf-8"))
    normalized = normalize_khmdhs_record(payload, resource=row.resource_type)
    has_supplier = bool(normalized.contractors or normalized.contractor)
    if dry_run:
        totals.reprocessed += 1
        totals.now_with_supplier += int(has_supplier)
        totals.source_has_no_supplier += int(not has_supplier)
        return
    async with conn.begin_nested():
        await upsert_act(conn, normalized=normalized, source_record_id=row.source_record_id)
    totals.reprocessed += 1
    totals.now_with_supplier += int(has_supplier)
    totals.source_has_no_supplier += int(not has_supplier)


async def run(args: argparse.Namespace) -> ReprocessTotals:
    roots = [Path(root).resolve() for root in args.payload_root]
    resources = [args.resource] if args.resource else (sorted(ALL_RESOURCES) if args.all else list(DEFAULT_RESOURCES))
    totals = ReprocessTotals()
    engine = create_async_engine(_to_asyncpg_url(args.database_url))
    try:
        async with engine.connect() as conn:
            after_id = args.start_after
            while args.limit is None or totals.selected < args.limit:
                batch_size = args.batch_size if args.limit is None else min(args.batch_size, args.limit - totals.selected)
                rows = (await conn.execute(build_selection(
                    resources=resources, all_acts=args.all, after_id=after_id, batch_size=batch_size,
                ))).all()
                if not rows:
                    break
                for row in rows:
                    totals.selected += 1
                    try:
                        await _reprocess_one(conn, row, roots, totals, args.dry_run)
                    except Exception as exc:  # noqa: BLE001 - one historical payload must not stop the run
                        totals.failed += 1
                        if len(totals.failures) < 20:
                            totals.failures.append(f"act={row.id} {type(exc).__name__}: {exc}")
                after_id = rows[-1].id
                if args.dry_run:
                    await conn.rollback()
                else:
                    await conn.commit()
                # Committed up to here; pass it as --start-after to resume.
                print(f"{totals.line()} last_act_id={after_id}", flush=True)
    finally:
        await engine.dispose()
    return totals


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument(
        "--payload-root", action="append", default=None,
        help="directory holding raw payloads; repeat for several (default: $RAW_STORE_ROOT and ./raw)",
    )
    parser.add_argument("--resource", choices=sorted(ALL_RESOURCES))
    parser.add_argument("--all", action="store_true", help="every current act, not only those without a supplier")
    parser.add_argument("--limit", type=int)
    parser.add_argument(
        "--batch-size", type=int, default=100,
        help="acts per transaction; keep it small when ingestion runs at the same time",
    )
    parser.add_argument("--start-after", type=uuid.UUID, help="resume after this act id (printed per batch)")
    parser.add_argument("--dry-run", action="store_true", help="normalise and count, write nothing")
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url or $DATABASE_URL is required")
    if args.payload_root is None:
        args.payload_root = [os.environ.get("RAW_STORE_ROOT", "./raw"), str(PROJECT_ROOT / "raw")]
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    totals = asyncio.run(run(args))
    print("reprocess complete: " + totals.line())
    for failure in totals.failures:
        print(f"  {failure}")


if __name__ == "__main__":
    main()
