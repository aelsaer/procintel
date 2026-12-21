"""Merging two records of one company, and undoing it.

A merge marks the duplicate MERGED (`entities.merged_into_id`) and moves its
records to the surviving company: awards, participations, payments, filings
and the rest. The move is what matters, because the analytics and the verdict
read those rows by entity id and do not follow `merged_into_id`. Every moved
row is listed in `entity_merge_moves`, so an undo moves back exactly those
rows and nothing that arrived later.

The duplicate's ΑΦΜ goes to the survivor as scheme `AFM_ALIAS`: the company's
own ΑΦΜ stays the one shown, and `find_or_create_entity_by_afm` sends later
records carrying the same mistyped ΑΦΜ to the survivor.

A row whose move would repeat a row the survivor already has (the same filing,
the same contact, the same framework lot) stays on the duplicate: the survivor
already holds that fact.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.domain.tables import entities, entity_merge_log, entity_merge_moves

ALIAS_SCHEME = "AFM_ALIAS"


class MergeError(ValueError):
    """The two companies cannot be merged, or the merge cannot be undone."""


@dataclass(frozen=True)
class Move:
    table: str
    column: str
    # Conditions under which a row of the survivor already holds the same fact;
    # `moved` is the duplicate's row and `other` the survivor's.
    same_as: tuple[str, ...] = ()
    # The column that finds the moved row again for an undo.
    key: str = "id"


MOVES: tuple[Move, ...] = (
    Move("act_parties", "entity_id"),
    Move("process_participations", "entity_id"),
    Move("procurement_processes", "buyer_entity_id"),
    Move("procurement_signals", "buyer_entity_id"),
    Move("decision_makers", "buyer_entity_id", (
        "other.full_name = moved.full_name", "other.decision_role = moved.decision_role",
        "other.source_system = moved.source_system", "other.source_identifier = moved.source_identifier",
    )),
    Move("framework_supplier_memberships", "supplier_entity_id", (
        "other.framework_act_id = moved.framework_act_id",
        "COALESCE(other.lot_identifier, '') = COALESCE(moved.lot_identifier, '')",
    )),
    Move("funding_project_participations", "entity_id", (
        "other.funding_project_id = moved.funding_project_id", "other.role = moved.role",
        "other.link_method = moved.link_method",
    )),
    Move("funding_project_bodies", "entity_id"),
    Move("funding_projects", "beneficiary_id"),
    Move("mef_expenses", "recipient_entity_id"),
    Move("mef_organizations", "entity_id"),
    Move("company_filings", "entity_id", ("other.source = moved.source", "other.reference = moved.reference")),
    Move("company_financials", "entity_id", ("other.fiscal_year = moved.fiscal_year",)),
    Move("company_web_facts", "entity_id", (
        "other.fact_type = moved.fact_type", "other.normalized_value = moved.normalized_value",
    )),
    Move("company_web_facts", "related_entity_id"),
    # One website per company (the entity id is the key): moved only when the
    # survivor has none.
    Move("company_websites", "entity_id", ("TRUE",), key="entity_id"),
    Move("entity_addresses", "entity_id"),
    Move("entity_company_snapshots", "entity_id"),
    Move("entity_contacts", "entity_id", (
        "other.contact_type = moved.contact_type", "other.value_normalized = moved.value_normalized",
        "other.source_record_id = moved.source_record_id",
    )),
    Move("entity_names", "entity_id"),
    Move("entity_vies_checks", "entity_id"),
    Move("media_mentions", "entity_id", ("other.article_id = moved.article_id",)),
    Move("media_searches", "entity_id", ("other.source_domain = moved.source_domain",), key="source_domain"),
    Move("entities", "merged_into_id"),
)


async def merge_entities(
    conn: AsyncConnection,
    *,
    merged_id: uuid.UUID,
    surviving_id: uuid.UUID,
    reason: str,
    evidence: dict[str, Any],
    performed_by: str,
    match_candidate_id: uuid.UUID | None = None,
) -> tuple[uuid.UUID, dict[str, int]]:
    """Merges `merged_id` into `surviving_id` in the caller's transaction and
    returns the merge log id with the rows moved per table."""
    if merged_id == surviving_id:
        raise MergeError("A company cannot be merged into itself")
    rows = {
        row.id: row
        for row in (await conn.execute(
            sa.select(entities.c.id, entities.c.status)
            .where(entities.c.id.in_([merged_id, surviving_id]))
            .order_by(entities.c.id)
            # Not FOR UPDATE: that would also block records being added for
            # these companies meanwhile (their foreign-key check takes KEY SHARE).
            .with_for_update(key_share=True)
        )).all()
    }
    if len(rows) != 2:
        raise MergeError("Both companies must exist")
    if any(row.status != "ACTIVE" for row in rows.values()):
        raise MergeError("Both companies must be active")

    merge_log_id = uuid.uuid4()
    await conn.execute(entity_merge_log.insert().values(
        id=merge_log_id, surviving_entity_id=surviving_id, merged_entity_id=merged_id,
        match_candidate_id=match_candidate_id, merge_reason=reason, evidence=evidence,
        performed_by=performed_by,
    ))
    moved: dict[str, int] = {}
    for move in MOVES:
        keys = await _move(conn, move, source=merged_id, target=surviving_id)
        if keys:
            await _record(conn, merge_log_id, move, keys)
            moved[f"{move.table}.{move.column}"] = len(keys)
    identifiers = await _move_identifiers(conn, merge_log_id, merged_id=merged_id, surviving_id=surviving_id)
    if identifiers:
        moved["entity_identifiers.entity_id"] = identifiers
    await conn.execute(entities.update().where(entities.c.id == merged_id).values(
        status="MERGED", merged_into_id=surviving_id, updated_at=sa.func.now(),
    ))
    return merge_log_id, moved


async def undo_merge(conn: AsyncConnection, merge_log_id: uuid.UUID, *, reverted_by: str) -> dict[str, int]:
    """Moves back what the merge moved and makes the duplicate active again."""
    log = (await conn.execute(
        sa.select(entity_merge_log).where(entity_merge_log.c.id == merge_log_id).with_for_update()
    )).first()
    if log is None:
        raise MergeError("Merge not found")
    if log.reverted_at is not None:
        raise MergeError("Merge has already been reverted")
    merged_id, surviving_id = log.merged_entity_id, log.surviving_entity_id

    recorded: dict[tuple[str, str], list[tuple[str, Any]]] = defaultdict(list)
    for row in (await conn.execute(
        sa.select(entity_merge_moves.c.table_name, entity_merge_moves.c.column_name,
                  entity_merge_moves.c.row_key, entity_merge_moves.c.previous)
        .where(entity_merge_moves.c.merge_log_id == merge_log_id)
    )).all():
        recorded[(row.table_name, row.column_name)].append((row.row_key, row.previous))

    restored: dict[str, int] = {}
    specs = {(move.table, move.column): move for move in MOVES}
    for (table, column), items in recorded.items():
        if table == "entity_identifiers":
            restored["entity_identifiers.entity_id"] = await _restore_identifiers(conn, items, merged_id=merged_id)
            continue
        move = specs.get((table, column))
        if move is None:
            raise MergeError(f"Unknown moved column {table}.{column}")
        restored[f"{table}.{column}"] = await _move_back(
            conn, move, [key for key, _ in items], merged_id=merged_id, surviving_id=surviving_id,
        )

    await conn.execute(entities.update().where(
        entities.c.id == merged_id, entities.c.merged_into_id == surviving_id,
    ).values(status="ACTIVE", merged_into_id=None, updated_at=sa.func.now()))
    await conn.execute(entity_merge_log.update().where(entity_merge_log.c.id == merge_log_id).values(
        reverted_at=sa.func.now(), reverted_by=reverted_by,
    ))
    return restored


async def move_leftovers(conn: AsyncConnection, merge_log_id: uuid.UUID) -> dict[str, int]:
    """Moves records that reached the duplicate after its merge, such as one
    the daily collector matched to it just before the merge committed. They
    are recorded under the same merge, so its undo moves them back too."""
    log = (await conn.execute(
        sa.select(entity_merge_log).where(entity_merge_log.c.id == merge_log_id).with_for_update(key_share=True)
    )).first()
    if log is None or log.reverted_at is not None:
        return {}
    moved: dict[str, int] = {}
    for move in MOVES:
        keys = await _move(conn, move, source=log.merged_entity_id, target=log.surviving_entity_id)
        if keys:
            await _record(conn, merge_log_id, move, keys)
            moved[f"{move.table}.{move.column}"] = len(keys)
    return moved


async def _move(conn: AsyncConnection, move: Move, *, source: uuid.UUID, target: uuid.UUID) -> list[str]:
    conflict = ""
    if move.same_as:
        conditions = " AND ".join(move.same_as)
        conflict = (
            f"AND NOT EXISTS (SELECT 1 FROM {move.table} AS other "
            f"WHERE other.{move.column} = :target AND {conditions})"
        )
    statement = sa.text(
        f"UPDATE {move.table} AS moved SET {move.column} = :target "
        f"WHERE moved.{move.column} = :source {conflict} "
        f"RETURNING moved.{move.key}::text"
    )
    return list((await conn.execute(statement, {"source": source, "target": target})).scalars())


async def _move_back(
    conn: AsyncConnection, move: Move, keys: list[str], *, merged_id: uuid.UUID, surviving_id: uuid.UUID,
) -> int:
    if move.key == "id":
        which, params = "id = ANY(CAST(:keys AS uuid[]))", {"keys": keys}
    elif move.key == move.column:
        which, params = "TRUE", {}
    else:
        which, params = f"{move.key} = ANY(:keys)", {"keys": keys}
    result = await conn.execute(
        sa.text(f"UPDATE {move.table} SET {move.column} = :merged WHERE {move.column} = :surviving AND {which}"),
        {"merged": merged_id, "surviving": surviving_id, **params},
    )
    return result.rowcount


async def _record(conn: AsyncConnection, merge_log_id: uuid.UUID, move: Move, keys: list[str]) -> None:
    await conn.execute(entity_merge_moves.insert(), [
        {"merge_log_id": merge_log_id, "table_name": move.table, "column_name": move.column, "row_key": key}
        for key in keys
    ])


async def _move_identifiers(
    conn: AsyncConnection, merge_log_id: uuid.UUID, *, merged_id: uuid.UUID, surviving_id: uuid.UUID,
) -> int:
    rows = (await conn.execute(sa.text(
        """
        WITH before AS (
            SELECT id, scheme FROM entity_identifiers WHERE entity_id = :merged FOR UPDATE
        )
        UPDATE entity_identifiers AS identifier
        SET entity_id = :surviving,
            scheme = CASE WHEN before.scheme = 'AFM' THEN :alias ELSE before.scheme END
        FROM before
        WHERE identifier.id = before.id
        RETURNING identifier.id::text AS id, before.scheme AS scheme
        """
    ), {"merged": merged_id, "surviving": surviving_id, "alias": ALIAS_SCHEME})).all()
    if rows:
        await conn.execute(entity_merge_moves.insert(), [
            {"merge_log_id": merge_log_id, "table_name": "entity_identifiers", "column_name": "entity_id",
             "row_key": row.id, "previous": {"scheme": row.scheme}}
            for row in rows
        ])
    return len(rows)


async def _restore_identifiers(conn: AsyncConnection, items: list[tuple[str, Any]], *, merged_id: uuid.UUID) -> int:
    restored = 0
    by_scheme: dict[str, list[str]] = defaultdict(list)
    for key, previous in items:
        by_scheme[(previous or {}).get("scheme", "AFM")].append(key)
    for scheme, keys in by_scheme.items():
        result = await conn.execute(sa.text(
            "UPDATE entity_identifiers SET entity_id = :merged, scheme = :scheme WHERE id = ANY(CAST(:keys AS uuid[]))"
        ), {"merged": merged_id, "scheme": scheme, "keys": keys})
        restored += result.rowcount
    return restored
