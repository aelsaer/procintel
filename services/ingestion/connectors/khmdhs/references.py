"""Group ΚΗΜΔΗΣ acts into procurements from the references they carry.

Every record names its relatives: an award its notice, requests and
contracts, a contract its award, a payment its contract. Acts that name the
same ΑΔΑΜ, or each other, are one procurement. That is what adamChain
answers one lookup at a time; here it takes none, so new records are grouped
in minutes instead of weeks.

Checked on 17 December 2026 against 78,965 acts grouped by adamChain: of
46,372 groups built from references one mixed two adamChain groups, and 97% of
adamChain's groups came out whole. The others miss a record that is not
loaded yet; `act_references` keeps the reference, so they join when it arrives.

    python -m services.ingestion.connectors.khmdhs.references link
    python -m services.ingestion.connectors.khmdhs.references read --payload-root ./raw
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import uuid
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Iterable, Sequence
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from .adamchain import _merge_process
from .db_writer import write_references
from .normalize import extract_references

LINK_METHOD = "KHMDHS_REFERENCE"
CREATED_BY = "services.ingestion.connectors.khmdhs.references"
MAX_MERGED_PROCESSES = 25  # more in one go points to a mistyped ΑΔΑΜ, not to one procurement
CHUNK = 1000
DEADLOCK, SERIALIZATION_FAILURE = "40P01", "40001"

# field -> (link type, True when the act itself is the source of the link).
# Same types and directions as adamchain._link_chain.
LINKS: dict[tuple[str, str], tuple[str, bool]] = {
    ("REQUEST", "previousRequestReferenceNumber"): ("APPROVES", True),
    ("REQUEST", "approvalRefNo"): ("APPROVES", False),
    ("REQUEST", "noticeRefNo"): ("ANNOUNCES", True),
    ("NOTICE", "approvedRequests.code"): ("ANNOUNCES", False),
    ("NOTICE", "auctionRefNo"): ("AWARDS", False),
    ("NOTICE", "amendedNoticeADAM"): ("AMENDS", True),
    ("NOTICE", "amendsNoticeRefNo"): ("AMENDS", False),
    ("AWARD", "noticeRefNo"): ("AWARDS", True),
    ("AWARD", "contractRefNo"): ("EXECUTES", True),
    ("AWARD", "amendedAuctionADAM"): ("AMENDS", True),
    ("AWARD", "amendsAuctionRefNo"): ("AMENDS", False),
    ("CONTRACT", "auctionRefNo"): ("EXECUTES", False),
    ("CONTRACT", "prevReferenceNo"): ("AMENDS", True),
    ("CONTRACT", "nextRefNo"): ("AMENDS", False),
    ("CONTRACT", "paymentRefNo"): ("PAYS", False),
    ("PAYMENT", "contractRefNo"): ("PAYS", True),
}


class _Groups:
    """Union-find over acts, processes and ΑΔΑΜ."""

    def __init__(self) -> None:
        self._parent: dict[object, object] = {}

    def find(self, node: object) -> object:
        parent = self._parent
        parent.setdefault(node, node)
        root = node
        while parent[root] != root:
            root = parent[root]
        while parent[node] != root:
            parent[node], node = root, parent[node]
        return root

    def union(self, a: object, b: object) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self._parent[ra] = rb


def plan_groups(
    rows: Iterable[tuple[str, uuid.UUID, uuid.UUID | None]],
) -> list[tuple[list[uuid.UUID], list[uuid.UUID]]]:
    """(acts without a process, processes) per procurement that needs work,
    from (ΑΔΑΜ named, act, the act's process) rows."""
    groups = _Groups()
    loose: set[uuid.UUID] = set()
    processes: set[uuid.UUID] = set()
    for adam, act_id, process_id in rows:
        node = ("process", process_id) if process_id else ("act", act_id)
        (processes.add(process_id) if process_id else loose.add(act_id))
        groups.union(("adam", adam), node)
    members: dict[object, tuple[list[uuid.UUID], list[uuid.UUID]]] = defaultdict(lambda: ([], []))
    for act_id in loose:
        members[groups.find(("act", act_id))][0].append(act_id)
    for process_id in processes:
        members[groups.find(("process", process_id))][1].append(process_id)
    return [(sorted(acts), sorted(found)) for acts, found in members.values() if acts or len(found) > 1]


async def _committed(conn: AsyncConnection, work: Callable[[], Awaitable[object]], *, attempts: int = 6) -> None:
    """Run `work` and commit it, again if it lost a deadlock: a bulk load may
    be updating the same acts."""
    for attempt in range(1, attempts + 1):
        try:
            await work()
            await conn.commit()
            return
        except DBAPIError as exc:
            await conn.rollback()
            if getattr(exc.orig, "sqlstate", None) not in {DEADLOCK, SERIALIZATION_FAILURE} or attempt == attempts:
                raise
            await asyncio.sleep(attempt)


_PLACEHOLDERS = sa.text(
    """
    INSERT INTO act_references (act_id, adam, field)
    SELECT i.act_id, i.value_normalized, 'referenceNumber'
    FROM act_identifiers i JOIN procurement_acts a ON a.id = i.act_id
    WHERE i.scheme = 'ADAM' AND a.is_current = FALSE
      AND NOT EXISTS (SELECT 1 FROM act_references r WHERE r.act_id = i.act_id)
    ON CONFLICT DO NOTHING
    """
)
_OPEN = sa.text(
    """
    WITH unsettled AS (
        SELECT r.adam FROM act_references r JOIN procurement_acts a ON a.id = r.act_id
        GROUP BY r.adam HAVING bool_or(a.process_id IS NULL) OR count(DISTINCT a.process_id) > 1
    )
    SELECT r.adam, r.act_id, a.process_id
    FROM unsettled u JOIN act_references r ON r.adam = u.adam JOIN procurement_acts a ON a.id = r.act_id
    """
)


async def link_acts(conn: AsyncConnection, *, dry_run: bool = False) -> Counter[str]:
    """Give every act with stored references its process: a new one, the one
    its relatives have, or the survivor when they turn out to be one
    procurement. Commits in chunks; safe to run again."""
    totals: Counter[str] = Counter()
    await conn.execute(_PLACEHOLDERS)
    if not dry_run:
        await conn.commit()
    plan = plan_groups((row.adam, row.act_id, row.process_id) for row in await conn.execute(_OPEN))
    if dry_run:
        await conn.rollback()
        for acts, processes in plan:
            held = len(processes) > MAX_MERGED_PROCESSES
            totals["groups held back"] += held
            totals["would link acts"] += 0 if held else len(acts)
            totals["would create processes"] += not processes
            totals["would extend processes"] += len(processes) == 1
            totals["would merge processes"] += 0 if held else max(0, len(processes) - 1)
            totals["largest merge"] = max(totals["largest merge"], len(processes))
        return totals
    await conn.commit()

    assignments: list[tuple[uuid.UUID, uuid.UUID]] = []
    created: list[uuid.UUID] = []
    touched: set[uuid.UUID] = set()
    for acts, processes in plan:
        if len(processes) > MAX_MERGED_PROCESSES:
            totals["groups held back"] += 1
            continue
        if len(processes) > 1:
            survivor = await _survivor(conn, processes)
            await _committed(conn, lambda: _merge(conn, survivor, processes))
            totals["processes merged"] += len(processes) - 1
        elif processes:
            survivor = processes[0]
        else:
            survivor = uuid.uuid4()
            created.append(survivor)
        touched.add(survivor)
        assignments += [(act_id, survivor) for act_id in acts]

    created_set = set(created)
    for chunk in _chunks(assignments):
        fresh = sorted({process for _, process in chunk if process in created_set})
        created_set.difference_update(fresh)
        await _committed(conn, lambda: _write(conn, chunk, fresh))
    totals["acts linked"] = len(assignments)
    totals["processes created"] = len(created)
    for chunk in _chunks(sorted(touched)):
        await _committed(conn, lambda: conn.execute(_SUMMARY, {"ids": chunk}))
    totals["links written"] = await write_links(conn)
    return totals


def _chunks(items: Sequence) -> Iterable[Sequence]:
    for start in range(0, len(items), CHUNK):
        yield items[start:start + CHUNK]


async def _survivor(conn: AsyncConnection, processes: list[uuid.UUID]) -> uuid.UUID:
    """The process observed first keeps its identity, as in adamChain merges."""
    return (await conn.execute(sa.text(
        "SELECT id FROM procurement_processes WHERE id = ANY(:ids) ORDER BY first_observed_at NULLS LAST, id LIMIT 1"
    ), {"ids": processes})).scalar_one()


async def _merge(conn: AsyncConnection, survivor: uuid.UUID, processes: list[uuid.UUID]) -> None:
    for other in processes:
        if other != survivor:
            await _merge_process(
                conn, survivor_id=survivor, merged_id=other, link_method=LINK_METHOD, performed_by=CREATED_BY,
                reason="a ΚΗΜΔΗΣ record names acts of two previously separate processes",
            )


async def _write(conn: AsyncConnection, assignments: Sequence[tuple[uuid.UUID, uuid.UUID]], fresh: list[uuid.UUID]) -> None:
    if fresh:
        await conn.execute(sa.text(
            """
            INSERT INTO procurement_processes (id, public_id, first_observed_at, last_observed_at)
            SELECT id, 'proc_' || left(replace(gen_random_uuid()::text, '-', ''), 20), now(), now()
            FROM unnest(CAST(:ids AS uuid[])) AS id
            """
        ), {"ids": fresh})
    params = {"acts": [act for act, _ in assignments], "processes": [process for _, process in assignments]}
    await conn.execute(sa.text(
        """
        INSERT INTO process_members (id, process_id, act_id, added_via)
        SELECT gen_random_uuid(), process_id, act_id, 'KHMDHS_REFERENCE'
        FROM unnest(CAST(:acts AS uuid[]), CAST(:processes AS uuid[])) AS t(act_id, process_id)
        ON CONFLICT (process_id, act_id) DO NOTHING
        """
    ), params)
    # acts that got a process meanwhile (adamChain, another run) keep it
    await conn.execute(sa.text(
        """
        UPDATE procurement_acts a SET process_id = t.process_id
        FROM unnest(CAST(:acts AS uuid[]), CAST(:processes AS uuid[])) AS t(act_id, process_id)
        WHERE a.id = t.act_id AND a.process_id IS NULL
        """
    ), params)


# Same rules as adamchain._sync_process_summary, for many processes at once.
_SUMMARY = sa.text(
    """
    WITH member AS (
        SELECT a.*, CASE a.act_type WHEN 'CONTRACT' THEN 0 WHEN 'AWARD' THEN 1 WHEN 'NOTICE' THEN 2
                                    WHEN 'REQUEST' THEN 3 WHEN 'PAYMENT' THEN 4 ELSE 99 END AS priority,
               COALESCE(a.submission_date, a.publication_date, a.decision_date) AS happened_on
        FROM procurement_acts a WHERE a.process_id = ANY(CAST(:ids AS uuid[]))
    ),
    titled AS (
        SELECT DISTINCT ON (process_id) process_id, title, normalized_title
        FROM member WHERE title IS NOT NULL AND title <> ''
        ORDER BY process_id, priority, happened_on NULLS LAST, id
    ),
    amounts AS (
        SELECT process_id,
               (array_agg(amount_gross ORDER BY priority, id) FILTER (WHERE act_type IN ('REQUEST', 'NOTICE') AND amount_gross IS NOT NULL))[1] AS estimated,
               (array_agg(amount_gross ORDER BY happened_on, id) FILTER (WHERE act_type = 'AWARD' AND amount_gross IS NOT NULL))[1] AS awarded,
               (array_agg(amount_gross ORDER BY happened_on, id) FILTER (WHERE act_type = 'CONTRACT' AND amount_gross IS NOT NULL))[1] AS contracted
        FROM member GROUP BY process_id
    ),
    buyer AS (
        SELECT DISTINCT ON (m.process_id) m.process_id, p.entity_id
        FROM member m JOIN act_parties p ON p.act_id = m.id AND p.party_role IN ('BUYER', 'CONTRACTING_AUTHORITY')
        ORDER BY m.process_id, m.priority, m.id
    )
    UPDATE procurement_processes target SET
        title = COALESCE(titled.title, target.title),
        normalized_title = COALESCE(titled.normalized_title, target.normalized_title),
        buyer_entity_id = COALESCE(buyer.entity_id, target.buyer_entity_id),
        estimated_value = COALESCE(amounts.estimated, target.estimated_value),
        awarded_value = COALESCE(amounts.awarded, target.awarded_value),
        current_contract_value = COALESCE(amounts.contracted, target.current_contract_value),
        lifecycle_status = CASE WHEN amounts.contracted IS NOT NULL THEN 'CONTRACTED'
                                WHEN amounts.awarded IS NOT NULL THEN 'AWARDED'
                                WHEN amounts.estimated IS NOT NULL THEN 'TENDERING'
                                ELSE target.lifecycle_status END,
        updated_at = now()
    FROM amounts
    LEFT JOIN titled ON titled.process_id = amounts.process_id
    LEFT JOIN buyer ON buyer.process_id = amounts.process_id
    WHERE target.id = amounts.process_id
    """
)


async def write_links(conn: AsyncConnection) -> int:
    """Typed links between two loaded acts, where a field states the relation
    and no link of that type exists yet."""
    rules = [(act, field, kind, outgoing) for (act, field), (kind, outgoing) in LINKS.items()]
    result = await conn.execute(sa.text(
        """
        INSERT INTO act_links (id, from_act_id, to_act_id, link_type, link_method, confidence, evidence, created_by)
        SELECT gen_random_uuid(), from_id, to_id, link_type, :method, 1.0,
               jsonb_build_object('source', 'reference', 'field', field), :created_by
        FROM (
            SELECT DISTINCT ON (from_id, to_id, link_type) from_id, to_id, link_type, field FROM (
                SELECT CASE WHEN rule.outgoing THEN a.id ELSE other.act_id END AS from_id,
                       CASE WHEN rule.outgoing THEN other.act_id ELSE a.id END AS to_id, rule.link_type, r.field
                FROM act_references r
                JOIN procurement_acts a ON a.id = r.act_id
                JOIN unnest(CAST(:acts AS text[]), CAST(:fields AS text[]), CAST(:kinds AS text[]), CAST(:outgoing AS boolean[]))
                     AS rule(act_type, field, link_type, outgoing) ON rule.act_type = a.act_type AND rule.field = r.field
                JOIN act_references other ON other.adam = r.adam AND other.field = 'referenceNumber'
            ) pairs WHERE from_id <> to_id
        ) wanted
        WHERE NOT EXISTS (
            SELECT 1 FROM act_links l
            WHERE l.from_act_id = wanted.from_id AND l.to_act_id = wanted.to_id AND l.link_type = wanted.link_type)
        ON CONFLICT (from_act_id, to_act_id, link_type) DO NOTHING
        """
    ), {
        "method": LINK_METHOD, "created_by": CREATED_BY, "acts": [r[0] for r in rules], "fields": [r[1] for r in rules],
        "kinds": [r[2] for r in rules], "outgoing": [r[3] for r in rules],
    })
    await conn.commit()
    return result.rowcount


# --- one-time: references of acts stored before they were kept ----------------


def _payload(uri: str, roots: Sequence[Path]) -> Path | None:
    """Absolute paths as they are (container runs); raw/... under each root's parent."""
    path = Path(uri)
    candidates = [path] if path.is_absolute() else [root.parent / path for root in roots]
    marker = "/raw/"
    if path.is_absolute() and marker in uri:
        candidates += [root / uri.split(marker, 1)[1] for root in roots]
    return next((candidate for candidate in candidates if candidate.is_file()), None)


async def read_references(conn: AsyncConnection, *, roots: Sequence[Path], limit: int | None = None) -> Counter[str]:
    """Store the references of acts that have none, from their raw payload.
    Payloads not found under `roots` are skipped and reported."""
    totals: Counter[str] = Counter()
    after: uuid.UUID | None = None
    while limit is None or totals["acts seen"] < limit:
        rows = (await conn.execute(sa.text(
            """
            SELECT a.id, s.resource_type, s.payload_uri
            FROM procurement_acts a JOIN source_records s ON s.id = a.source_record_id
            WHERE a.is_current AND s.source_system = 'KHMDHS' AND s.resource_type <> 'adamChain'
              AND (CAST(:after AS uuid) IS NULL OR a.id > CAST(:after AS uuid))
              AND NOT EXISTS (SELECT 1 FROM act_references r WHERE r.act_id = a.id)
            ORDER BY a.id LIMIT :batch
            """
        ), {"after": after, "batch": 1000})).all()
        if not rows:
            break
        found: list[tuple[uuid.UUID, list[tuple[str, str]]]] = []
        for row in rows:
            totals["acts seen"] += 1
            path = _payload(row.payload_uri, roots)
            if path is None:
                totals["payload not here"] += 1
                continue
            try:
                found.append((row.id, extract_references(
                    json.loads(path.read_text(encoding="utf-8")), resource=row.resource_type)))
            except (ValueError, KeyError, TypeError):
                totals["unreadable"] += 1
        for start in range(0, len(found), 100):
            part = found[start:start + 100]

            async def store() -> None:
                for act_id, references in part:
                    await write_references(conn, act_id=act_id, references=references)

            await _committed(conn, store)
            totals["acts read"] += len(part)
        after = rows[-1].id
    return totals


async def _main(args: argparse.Namespace) -> None:
    engine = create_async_engine(args.database_url.replace("postgresql://", "postgresql+asyncpg://", 1))
    try:
        async with engine.connect() as conn:
            if args.command == "read":
                totals = await read_references(conn, roots=[Path(r).resolve() for r in args.payload_root], limit=args.limit)
            else:
                totals = await link_acts(conn, dry_run=args.dry_run)
        print(f"references {args.command}: " + (", ".join(f"{k}={v}" for k, v in sorted(totals.items())) or "nothing to do"))
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    commands = parser.add_subparsers(dest="command", required=True)
    link = commands.add_parser("link", help="group acts and write typed links")
    link.add_argument("--dry-run", action="store_true", help="report what would change, write nothing")
    read = commands.add_parser("read", help="store the references of acts loaded before they were kept")
    read.add_argument("--payload-root", action="append", default=[])
    read.add_argument("--limit", type=int)
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url or $DATABASE_URL is required")
    asyncio.run(_main(args))


if __name__ == "__main__":
    main()
