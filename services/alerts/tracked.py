"""Changes to tracked tenders reach the owner the same night (plan item 1.4).

A tender is tracked while it is in the pipeline (watching to bidding) or has
an open bid workspace. After the night's acts are stored and linked, each
tracked tender's official events (``services.product.what_changed``, the
"Τι άλλαξε;" view) are compared with what was seen the night before:

- every new event is one alert: published, amended, extended (a contract
  amendment), cancelled, awarded, signed;
- a moved deadline is one alert with the old and the new date, however it
  moved (an amendment, or the notice corrected in place); the amendment that
  moved it is folded into it, so it is not reported twice;
- payments are not alerts, nor is anything "around" the tender.

An event is known by its kind and its act (acts keep their id when the source
corrects them), so a corrected title or budget does not repeat an alert. The
first check of a tender only records what it has: tracking a tender does not
replay its history. A second run with nothing new sends nothing; the
``alert_events`` unique index guards the same.

The alerts go to the user's "tracked tenders" rule (migration 85), made here
when missing. It delivers at once: in the app's inbox, and by e-mail once the
SMTP settings are in place. A paused rule gets nothing, but its tenders are
still checked, so un-pausing does not replay the pause.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Iterable

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.domain.tables import alert_events
from packages.tenancy import all_tenant_ids, tenant_session
from services.product.verdict import greek_day
from services.product.what_changed import TENDER, Act, Event, _quoted, build_changes, chains, tender_acts

from .delivery import DeliveryChannel
from .email_delivery import SmtpConfig, is_valid_email_address

logger = logging.getLogger("procintel.alerts.tracked")

EVENT_TYPE = "tender.changed"
SYSTEM_KIND = "TRACKED_TENDERS"
RULE_NAME = "Αλλαγές σε διαγωνισμούς που παρακολουθώ"
DEADLINE_MOVED = "DEADLINE_MOVED"
PIPELINE_STAGES = ("WATCHING", "QUALIFYING", "BID_NO_BID", "BIDDING")
WORKSPACE_STATUSES = ("QUALIFYING", "PREPARING", "REVIEW", "SUBMITTED")
# Not changes of the tender itself.
_NOT_ALERTED = {"PAID"}
# Events whose sentence says what happened; for the rest (a decision in
# Διαύγεια, a notice in TED) the act's title is added.
_SELF_EXPLAINED = {"REQUESTED", "PUBLISHED", "AMENDED", "AWARDED", "SIGNED", "CANCELLED"}


@dataclass(frozen=True)
class TrackedChange:
    key: str
    kind: str
    on: date
    text: str
    adam: str | None = None
    url: str | None = None
    deadline_from: datetime | None = None
    deadline_to: datetime | None = None

    def payload(self, *, process_id: uuid.UUID, title: str | None) -> dict[str, Any]:
        body: dict[str, Any] = {
            "title": title, "text": self.text, "kind": self.kind, "on": self.on.isoformat(),
            "process_id": str(process_id), "adam": self.adam, "url": self.url,
        }
        if self.deadline_from and self.deadline_to:
            body["deadline_from"] = self.deadline_from.isoformat()
            body["deadline_to"] = self.deadline_to.isoformat()
        return {key: value for key, value in body.items() if value is not None}


@dataclass
class Seen:
    keys: set[str]
    deadline: datetime | None


@dataclass
class TrackedRun:
    tenders: int = 0
    first_checks: int = 0
    changes: int = 0
    alerts: int = 0
    rules_made: int = 0
    failed: int = 0
    by_kind: dict[str, int] = field(default_factory=dict)


# --- pure -------------------------------------------------------------------


def event_key(event: Event) -> str | None:
    """How an event is known from one night to the next: its kind and act."""
    if event.scope != TENDER or event.kind in _NOT_ALERTED or event.act_id is None:
        return None
    return f"{event.kind}:{event.act_id}"


def current_deadline(acts: list[Act], amends: Iterable[tuple[uuid.UUID, uuid.UUID]]) -> datetime | None:
    """The deadline as it stands: the latest version of the latest notice."""
    amends = list(amends)
    linked = chains(acts, amends)
    in_chain = {act.id for chain in linked for act in chain}
    latest = [chain[-1] for chain in linked if chain[0].act_type == "NOTICE"]
    latest += [act for act in acts if act.act_type == "NOTICE" and act.id not in in_chain]
    dated = [act for act in latest if act.deadline is not None]
    if not dated:
        return None
    return max(dated, key=lambda act: (act.on or date.min, act.deadline)).deadline


def new_changes(events: list[Event], seen: Seen, deadline: datetime | None, *,
                today: date, titles: dict[uuid.UUID, str] | None = None) -> tuple[list[TrackedChange], Seen]:
    """What is new since ``seen``, and what is seen after it."""
    keyed = [(key, event) for event in events if (key := event_key(event)) is not None]
    fresh = [(key, event) for key, event in keyed if key not in seen.keys]
    # One alert per act: an act that is new and also a cancellation is the cancellation.
    cancelling = {event.act_id for _, event in fresh if event.kind == "CANCELLED"}
    fresh = [(key, event) for key, event in fresh if event.kind == "CANCELLED" or event.act_id not in cancelling]
    # A deadline that cannot be read tonight (a notice held back by the quality
    # checks) is not a change; the last one known stays.
    after = Seen(seen.keys | {key for key, _ in keyed}, deadline if deadline is not None else seen.deadline)
    changes: list[TrackedChange] = []

    before = seen.deadline
    if before is not None and deadline is not None and greek_day(before) != greek_day(deadline):
        movers = [event for _, event in fresh
                  if event.kind == "AMENDED" and event.act_type == "NOTICE" and "deadline" in event.changed]
        direction = "μετατέθηκε" if deadline > before else "έγινε νωρίτερα"
        text = f"Η προθεσμία {direction}: από {greek_day(before)} σε {greek_day(deadline)}."
        source = movers[-1] if movers else None
        if source is not None and set(source.changed) - {"deadline"}:
            text += f" {source.text}"
        changes.append(TrackedChange(
            key=f"{DEADLINE_MOVED}:{deadline.isoformat()}", kind=DEADLINE_MOVED,
            on=source.on if source else today, text=text,
            adam=source.adam if source else None, url=source.url if source else None,
            deadline_from=before, deadline_to=deadline,
        ))
        folded = {id(event) for event in movers}
        fresh = [(key, event) for key, event in fresh if id(event) not in folded]

    for key, event in sorted(fresh, key=lambda item: (item[1].on, item[0])):
        text = event.text
        title = (titles or {}).get(event.act_id) if event.act_id else None
        if event.kind not in _SELF_EXPLAINED and title:
            text = f"{text.rstrip('.')}: {_quoted(title)}."
        changes.append(TrackedChange(key=key, kind=event.kind, on=event.on, text=text,
                                     adam=event.adam, url=event.url))
    return changes, after


def change_hash(process_id: uuid.UUID, change: TrackedChange) -> str:
    return hashlib.sha256(f"{process_id}|{change.key}".encode("utf-8")).hexdigest()


# --- database ---------------------------------------------------------------

_TRACKED = sa.text("""
    SELECT COALESCE(p.merged_into_process_id, p.id) AS process_id, t.user_id
    FROM (
        SELECT process_id, user_id FROM opportunity_pipeline_items
        WHERE tenant_id = :tenant AND stage = ANY(CAST(:stages AS text[]))
        UNION
        SELECT w.process_id, COALESCE(w.owner_user_id, (
            SELECT m.user_id FROM tenant_memberships m
            WHERE m.tenant_id = w.tenant_id AND m.role = 'OWNER' ORDER BY m.created_at LIMIT 1)) AS user_id
        FROM bid_workspaces w
        WHERE w.tenant_id = :tenant AND w.status = ANY(CAST(:statuses AS text[]))
    ) t JOIN procurement_processes p ON p.id = t.process_id
    WHERE t.user_id IS NOT NULL
""")

_RULE = sa.text("""
    INSERT INTO alert_rules (tenant_id, user_id, name, event_types, filters, schedule, delivery_channels, system_kind)
    VALUES (:tenant, :user, :name, ARRAY[:event_type], '{}'::jsonb, 'IMMEDIATE', ARRAY['IN_APP'], :kind)
    ON CONFLICT (tenant_id, user_id, system_kind) WHERE system_kind IS NOT NULL DO NOTHING
    RETURNING id
""")

_RULES = sa.text("""
    SELECT r.id, r.user_id, r.is_active, u.email,
           EXISTS (SELECT 1 FROM alert_delivery_targets d
                   WHERE d.alert_rule_id = r.id AND d.channel_type = 'EMAIL') AS has_email
    FROM alert_rules r JOIN users u ON u.id = r.user_id
    WHERE r.tenant_id = :tenant AND r.system_kind = :kind AND r.user_id = ANY(CAST(:users AS uuid[]))
""")

_EMAIL_TARGET = sa.text("""
    INSERT INTO alert_delivery_targets (alert_rule_id, channel_type, target) VALUES (:rule, 'EMAIL', :email)
""")

_SEEN = sa.text("SELECT seen, deadline FROM tracked_tender_checks WHERE tenant_id = :tenant AND process_id = :process")

_SAVE = sa.text("""
    INSERT INTO tracked_tender_checks (tenant_id, process_id, seen, deadline)
    VALUES (:tenant, :process, CAST(:seen AS text[]), :deadline)
    ON CONFLICT (tenant_id, process_id) DO UPDATE
       SET seen = EXCLUDED.seen, deadline = EXCLUDED.deadline, checked_at = now()
""")

_TITLE = sa.text("SELECT title FROM procurement_processes WHERE id = :process")


_START = sa.text("""
    INSERT INTO tracked_tender_checks (tenant_id, process_id, seen, deadline)
    VALUES (:tenant, :process, CAST(:seen AS text[]), :deadline)
    ON CONFLICT (tenant_id, process_id) DO UPDATE
       SET seen = EXCLUDED.seen, deadline = EXCLUDED.deadline, first_checked_at = now(), checked_at = now()
     WHERE tracked_tender_checks.checked_at < now() - interval '2 days'
""")


async def start_tracking(conn: AsyncConnection, *, tenant_id: uuid.UUID, process_id: uuid.UUID,
                         today: date | None = None) -> None:
    """Record what a tender has when the owner starts tracking it, so that
    night's run alerts on what arrives after, not on its history. A tender
    checked in the last two days is still tracked and keeps what it has. Runs
    in a savepoint and never fails the request that tracks the tender."""
    try:
        async with conn.begin_nested():
            own = await tender_acts(conn, process_id)
            events = build_changes(process_id, own.acts, amends=own.amends, cancels=own.cancels).events
            _, after = new_changes(events, Seen(set(), None), current_deadline(own.acts, own.amends),
                                   today=today or date.today())
            await conn.execute(_START, {"tenant": tenant_id, "process": process_id,
                                        "seen": sorted(after.keys), "deadline": after.deadline})
    except Exception as exc:  # noqa: BLE001 - the nightly run records it instead
        logger.warning("could not record tracked tender %s (%s); the nightly run will", process_id,
                       type(exc).__name__, extra={"event": "tracked_tender_not_recorded"})


def _smtp_ready() -> bool:
    try:
        SmtpConfig.from_env()
    except RuntimeError:
        return False
    return True


async def _rules(conn: AsyncConnection, tenant_id: uuid.UUID, users: set[uuid.UUID], run: TrackedRun) -> dict:
    """Each tracking user's rule, made when missing. With SMTP set up, a rule
    that never had an e-mail target gets the user's address (a target the user
    turned off stays off)."""
    for user_id in users:
        made = (await conn.execute(_RULE, {"tenant": tenant_id, "user": user_id, "name": RULE_NAME,
                                           "event_type": EVENT_TYPE, "kind": SYSTEM_KIND})).first()
        run.rules_made += made is not None
    rows = (await conn.execute(_RULES, {"tenant": tenant_id, "kind": SYSTEM_KIND,
                                        "users": [str(user) for user in users]})).all()
    if _smtp_ready():
        for row in rows:
            if not row.has_email and row.email and is_valid_email_address(row.email):
                await conn.execute(_EMAIL_TARGET, {"rule": row.id, "email": row.email})
                await conn.execute(sa.text(
                    "UPDATE alert_rules SET delivery_channels = ARRAY['IN_APP', 'EMAIL'] WHERE id = :rule"),
                    {"rule": row.id})
    return {row.user_id: row for row in rows}


async def check_tender(
    conn: AsyncConnection, *, tenant_id: uuid.UUID, process_id: uuid.UUID, rules: list[Any],
    delivery_channel: DeliveryChannel, run: TrackedRun, today: date | None = None,
) -> list[TrackedChange]:
    today = today or date.today()
    own = await tender_acts(conn, process_id)
    events = build_changes(process_id, own.acts, amends=own.amends, cancels=own.cancels).events
    deadline = current_deadline(own.acts, own.amends)
    row = (await conn.execute(_SEEN, {"tenant": tenant_id, "process": process_id})).first()
    titles = {act.id: act.title for act in own.acts if act.title}
    if row is None:
        _, after = new_changes(events, Seen(set(), None), deadline, today=today)
        run.first_checks += 1
        changes: list[TrackedChange] = []
    else:
        changes, after = new_changes(events, Seen(set(row.seen or ()), row.deadline), deadline,
                                     today=today, titles=titles)
    await conn.execute(_SAVE, {"tenant": tenant_id, "process": process_id,
                               "seen": sorted(after.keys), "deadline": after.deadline})
    if not changes:
        return []
    title = (await conn.execute(_TITLE, {"process": process_id})).scalar()
    for change in changes:
        run.changes += 1
        run.by_kind[change.kind] = run.by_kind.get(change.kind, 0) + 1
        payload = change.payload(process_id=process_id, title=title)
        for rule in rules:
            if not rule.is_active:
                continue
            inserted = (await conn.execute(
                pg_insert(alert_events).values(
                    id=uuid.uuid4(), alert_rule_id=rule.id, canonical_object_type="procurement_processes",
                    canonical_object_id=process_id, event_type=EVENT_TYPE,
                    material_change_hash=change_hash(process_id, change), payload=payload,
                ).on_conflict_do_nothing(
                    index_elements=["alert_rule_id", "canonical_object_id", "event_type", "material_change_hash"],
                ).returning(alert_events.c.id)
            )).first()
            if inserted is None:
                continue
            run.alerts += 1
            await delivery_channel.deliver(conn, alert_rule_id=rule.id, tenant_id=tenant_id,
                                           alert_event_id=inserted.id, event_type=EVENT_TYPE, payload=payload)
    return changes


async def notify_tracked_changes(conn: AsyncConnection, *, delivery_channel: DeliveryChannel,
                                 today: date | None = None) -> TrackedRun:
    """The nightly step: every workspace's tracked tenders. Commits per tender,
    so one broken tender neither stops the others nor loses their state."""
    run = TrackedRun()
    for tenant_id in await all_tenant_ids(conn):
        async with tenant_session(conn, tenant_id):
            rows = (await conn.execute(_TRACKED, {"tenant": tenant_id, "stages": list(PIPELINE_STAGES),
                                                  "statuses": list(WORKSPACE_STATUSES)})).all()
            if not rows:
                continue
            tracked: dict[uuid.UUID, set[uuid.UUID]] = {}
            for row in rows:
                tracked.setdefault(row.process_id, set()).add(row.user_id)
            rules = await _rules(conn, tenant_id, {user for users in tracked.values() for user in users}, run)
            await conn.commit()
            for process_id, users in tracked.items():
                run.tenders += 1
                try:
                    await check_tender(conn, tenant_id=tenant_id, process_id=process_id,
                                       rules=[rules[user] for user in users if user in rules],
                                       delivery_channel=delivery_channel, run=run, today=today)
                    await conn.commit()
                except Exception as exc:  # noqa: BLE001 - the other tenders must still be checked
                    await conn.rollback()
                    run.failed += 1
                    logger.error("tracked tender %s: FAILED (%s: %s)", process_id, type(exc).__name__, exc,
                                 extra={"event": "tracked_tender_failed", "process_id": str(process_id)})
    return run
