"""The owner's marks on one tender, from the tender page or the list.

INVITATION: did the buyer ask the company for an offer? A direct award goes
only to the companies the buyer asks. The answer holds for the version of the
notice it was given for (`scope_info`), as the decision desk's access review
does, and both count: the later one wins.

OVERRIDE: the company bids although the measured odds say the buyer keeps
this work for companies it knows (`CLOSED_RULES`). It needs a reason and
stays until withdrawn, so the bid's outcome can be set against those odds.

Marks are never changed: a new mark replaces the one before it.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncConnection

Lot = Annotated[str, Field(min_length=1, max_length=80)]
INVITATION_STATUSES = ("CONFIRMED", "REFUSED", "UNKNOWN")


class _Mark(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    lot: Lot = "ALL"


class InvitationMark(_Mark):
    status: Literal["CONFIRMED", "REFUSED", "UNKNOWN"]


class OverrideMark(_Mark):
    reason: str = Field(min_length=10, max_length=500)


class Withdrawal(_Mark):
    pass


_LATEST = sa.text(
    """
    SELECT DISTINCT ON (kind) kind, status, version, rule, reason, recorded_at, seq
    FROM tender_marks
    WHERE tenant_id = :tenant AND company_afm = :afm AND process_id = :process AND lot = :lot
    ORDER BY kind, seq DESC
    """
)


async def latest(conn: AsyncConnection, key: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The newest mark of each kind for this tender and lot."""
    rows = (await conn.execute(_LATEST, key)).mappings().all()
    return {row["kind"]: dict(row) for row in rows}


async def active_override(conn: AsyncConnection, key: dict[str, Any]) -> dict[str, Any] | None:
    mark = (await latest(conn, key)).get("OVERRIDE")
    return mark if mark and mark["status"] == "ACTIVE" else None


async def state(conn: AsyncConnection, key: dict[str, Any], version: str) -> dict[str, Any]:
    """What the owner said, for the tender page: the last invitation answer
    (and whether it was given for the notice as it is now) and the override
    in force."""
    marks = await latest(conn, key)
    invitation = marks.get("INVITATION")
    override = marks.get("OVERRIDE")
    active = override if override and override["status"] == "ACTIVE" else None
    return {
        "invitation": invitation["status"] if invitation else None,
        "invitation_at": invitation["recorded_at"] if invitation else None,
        "invitation_current": bool(invitation and invitation["version"] == version),
        "override": active["reason"] if active else None,
        "override_rule": active["rule"] if active else None,
        "override_at": active["recorded_at"] if active else None,
    }


_INSERT = sa.text(
    """
    INSERT INTO tender_marks (tenant_id, company_afm, process_id, lot, kind, status, version, rule, reason, actor_id)
    VALUES (:tenant, :afm, :process, :lot, :kind, :status, :version, :rule, :reason, :actor)
    RETURNING seq, recorded_at
    """
)


async def add(
    conn: AsyncConnection, key: dict[str, Any], actor: uuid.UUID, *, kind: str, status: str,
    version: str | None = None, rule: str | None = None, reason: str | None = None,
) -> tuple[int, datetime]:
    row = (await conn.execute(_INSERT, dict(
        key, actor=actor, kind=kind, status=status, version=version, rule=rule, reason=reason,
    ))).one()
    return int(row.seq), row.recorded_at
