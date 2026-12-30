"""Alert rule evaluation — description.txt §32.

`evaluate_and_fire()` is fired from the ΚΗΜΔΗΣ pipeline's
`on_ingest_result` hook (wired in `connectors/khmdhs/cli.py`) after
`upsert_act` reports an insert or a material-field change (§32.3:
amount/status changed — the fields `db_writer.py::_MATERIAL_ACT_FIELDS`
tracks). Event type is derived from the act's own `act_type` via
`_EVENT_TYPES_BY_ACT_TYPE` — REQUEST/NOTICE produce `opportunity.*`
(pre-award tender activity), CONTRACT produces `contract.*`, PAYMENT
produces `payment.detected` (a single event type either way — §30.5 lists
no separate "payment.modified"). AWARD acts (the `auction` ΚΗΜΔΗΣ resource)
intentionally produce no event — nothing in §30.5's list maps to it.

Three more of §30.5's event types are produced elsewhere, not from this
act-upsert hook, since they're not procurement_acts-keyed events:
`evaluate_company_status_change_and_fire()` (called from
`connectors/khmdhs/cli.py` after `gemi/resolve.py::resolve_company_snapshot`
reports an actual status transition — a *different* field changing, e.g.
the registered office, does not fire this), `evaluate_buyer_new_procurement_and_fire()`
(called from `adamchain.py`'s process-*creation* branch — only when a
brand-new `procurement_processes` row is created for a buyer, not when an
existing one is extended), and `evaluate_expiring_contracts_and_fire()`
(NOT triggered by any upsert — a time-based scan over currently-active
contracts nearing their `end_date`; nothing in this codebase schedules
periodic jobs yet, so this needs to be invoked by an external cron-like
caller, consistent with "every run is a manual CLI invocation" elsewhere).

`alert.triggered` (§30.5's last event type) is deliberately not
implemented as its own evaluatable condition — it reads as the delivery
envelope concept itself (event ID, idempotency key, retry policy,
signature), which `DeliveryChannel.deliver()` already stands in for, not a
new source condition to detect.

Deduplication is enforced at the database level via `alert_events`' unique
index on (alert_rule_id, canonical_object_id, event_type,
material_change_hash) (§32.2) via INSERT ... ON CONFLICT DO NOTHING — so
calling any of the fire functions twice for the same (rule, object,
changed-fields) combination delivers at most once.

Filter matching (`rule_matches`) covers CPV prefixes, title keywords, NUTS,
municipality, buyer/supplier ids and amount ranges, aligned with the
business-profile shape used by the product. A record whose CPV codes span
many divisions matches a CPV filter only on its main codes; see
`field_cpv_codes`.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Sequence

import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.domain.tables import act_cpv_codes, act_locations, act_parties, alert_events, alert_rules, procurement_acts
from packages.tenancy import all_tenant_ids, tenant_session
from services.ingestion.connectors.khmdhs.db_writer import ActUpsertResult
from services.search_index.lexical import lexical_query_matches, taxonomy_cpv_values

from .delivery import DeliveryChannel

_EVENT_TYPES_BY_ACT_TYPE: dict[str, tuple[str, str]] = {
    # act_type -> (event type when is_new, event type when materially changed)
    "REQUEST": ("opportunity.created", "opportunity.updated"),
    "NOTICE": ("opportunity.created", "opportunity.updated"),
    "CONTRACT": ("contract.created", "contract.modified"),
    "PAYMENT": ("payment.detected", "payment.detected"),
}

EXPIRING_CONTRACT_WINDOW_DAYS = 30

# A record whose CPV codes reach this many divisions (the first two digits) is
# a list of everything it might buy: a budget request, a year's purchases, a
# festival. Supply plus installation plus upkeep stays below it.
BROAD_RECORD_CPV_DIVISIONS = 4


def material_change_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    return [value]


def _normalize_text(value: str | None) -> str:
    if not value:
        return ""
    decomposed = unicodedata.normalize("NFD", value.casefold())
    accentless = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^a-z0-9α-ω]+", " ", accentless).strip()


def field_cpv_codes(context: dict[str, Any]) -> list[str]:
    """The CPV codes that say what a record is about.

    Most records list a few codes and all of them count. A record whose codes
    span `BROAD_RECORD_CPV_DIVISIONS` or more divisions names every line it
    might buy, so only its main codes (the one each act marks as primary)
    count, together with its codes in the same CPV group (first three digits)
    as a main code: copy paper in a stationery tender, heating works in an
    electrical one. A context without `main_cpv_codes` keeps all its codes."""
    codes = [str(code) for code in context.get("cpv_codes") or []]
    main_codes = context.get("main_cpv_codes")
    if main_codes is None:
        return codes
    if len({code[:2] for code in codes}) < BROAD_RECORD_CPV_DIVISIONS:
        return codes
    main = [str(code) for code in main_codes]
    main_groups = {code[:3] for code in main}
    return list(dict.fromkeys([*main, *(code for code in codes if code[:3] in main_groups)]))


def _keyword_matches(keyword: str, title: str) -> bool:
    return lexical_query_matches(keyword, title)


async def _fire_event(
    conn: AsyncConnection,
    *,
    delivery_channel: DeliveryChannel,
    event_type: str,
    canonical_object_type: str,
    canonical_object_id: uuid.UUID,
    context: dict[str, Any],
    change_payload: dict[str, Any],
    rules: Sequence[Any] | None = None,
) -> int:
    """Shared rule-matching + dedup-insert + deliver core used by every
    `evaluate_*_and_fire()` function below — the only thing that differs
    between `contract.created` and `company.status_changed` etc. is which
    object the event is about and what context `rule_matches()` sees, not
    the matching/dedup/delivery mechanics themselves."""
    rule_rows = (
        rules
        if rules is not None
        else (
            await conn.execute(
                select(alert_rules).where(
                    alert_rules.c.is_active.is_(True),
                    alert_rules.c.event_types.any(event_type),
                )
            )
        ).all()
    )

    change_hash = material_change_hash(change_payload)
    fired_count = 0

    for rule in rule_rows:
        if not rule_matches(rule.filters or {}, context):
            continue

        insert_stmt = (
            pg_insert(alert_events)
            .values(
                id=uuid.uuid4(),
                alert_rule_id=rule.id,
                canonical_object_type=canonical_object_type,
                canonical_object_id=canonical_object_id,
                event_type=event_type,
                material_change_hash=change_hash,
                payload={**change_payload, "object_id": str(canonical_object_id)},
            )
            .on_conflict_do_nothing(
                index_elements=["alert_rule_id", "canonical_object_id", "event_type", "material_change_hash"]
            )
            .returning(alert_events.c.id)
        )
        newly_inserted = (await conn.execute(insert_stmt)).first()
        if newly_inserted is not None:
            fired_count += 1
            if rule.schedule == "IMMEDIATE":
                await delivery_channel.deliver(
                    conn,
                    alert_rule_id=rule.id,
                    tenant_id=rule.tenant_id,
                    alert_event_id=newly_inserted.id,
                    event_type=event_type,
                    payload={**change_payload, "object_id": str(canonical_object_id)},
                )

        await conn.execute(
            alert_rules.update()
            .where(alert_rules.c.id == rule.id)
            .values(last_evaluated_at=sa.func.now())
        )

    return fired_count


def rule_matches(filters: dict[str, Any], context: dict[str, Any]) -> bool:
    excluded_cpv_prefixes = [
        str(v)
        for v in (
            _as_list(filters.get("excluded_cpv_prefix"))
            + _as_list(filters.get("excluded_cpv_prefixes"))
        )
        if str(v).strip()
    ]
    if excluded_cpv_prefixes and any(
        str(code).startswith(prefix)
        for code in context.get("cpv_codes", [])
        for prefix in excluded_cpv_prefixes
    ):
        return False

    title = _normalize_text(context.get("title"))
    excluded_keywords = [
        _normalize_text(str(v))
        for v in (
            _as_list(filters.get("excluded_keyword"))
            + _as_list(filters.get("excluded_keywords"))
        )
        if str(v).strip()
    ]
    if any(_keyword_matches(keyword, title) for keyword in excluded_keywords):
        return False

    cpv_prefixes = [str(v) for v in (_as_list(filters.get("cpv_prefix")) + _as_list(filters.get("cpv_prefixes")))]
    field_codes = field_cpv_codes(context)
    cpv_matches = bool(cpv_prefixes) and any(
        code.startswith(prefix) for code in field_codes for prefix in cpv_prefixes
    )

    nuts_filters = [str(v).upper() for v in (_as_list(filters.get("nuts_code")) + _as_list(filters.get("nuts_codes")))]
    if nuts_filters and not any(
        str(code).upper().startswith(prefix) for code in context.get("nuts_codes", []) for prefix in nuts_filters
    ):
        return False

    municipality = str(filters.get("municipality") or "").strip()
    if municipality and not any(
        lexical_query_matches(municipality, str(location))
        for location in context.get("location_names", [])
    ):
        return False

    keywords = [_normalize_text(str(v)) for v in (_as_list(filters.get("keyword")) + _as_list(filters.get("keywords")))]
    keyword_matches = bool(keywords) and any(_keyword_matches(keyword, title) for keyword in keywords)
    taxonomy_mode = str(filters.get("taxonomy_match_mode") or "").upper()
    taxonomy_match_any = taxonomy_mode == "ANY" or bool(filters.get("taxonomy_match_any"))
    if taxonomy_mode == "KEYWORD_REQUIRED":
        exact_cpvs = taxonomy_cpv_values(
            cpv_prefixes,
            match_mode=taxonomy_mode,
            has_keywords=bool(keywords),
        )
        exact_cpv_matches = bool(exact_cpvs) and any(
            code.startswith(prefix)
            for code in field_codes
            for prefix in exact_cpvs
        )
        if keywords and not (keyword_matches or exact_cpv_matches):
            return False
        if not keywords and cpv_prefixes and not cpv_matches:
            return False
    elif taxonomy_mode == "CPV_AND_KEYWORD":
        if cpv_prefixes and not cpv_matches:
            return False
        if keywords and not keyword_matches:
            return False
    elif taxonomy_match_any:
        if (cpv_prefixes or keywords) and not (cpv_matches or keyword_matches):
            return False
    elif cpv_prefixes and not cpv_matches:
        return False
    if keywords:
        if (
            taxonomy_mode not in {"CPV_AND_KEYWORD", "KEYWORD_REQUIRED"}
            and not taxonomy_match_any
            and not all(_keyword_matches(keyword, title) for keyword in keywords)
        ):
            return False

    buyer_id = filters.get("buyer_id")
    if buyer_id and buyer_id != context.get("buyer_id"):
        return False

    supplier_id = filters.get("supplier_id")
    if supplier_id and supplier_id != context.get("supplier_id"):
        return False

    amount_gross = context.get("amount_gross")
    amount_min = filters.get("amount_min")
    if amount_min is not None and (amount_gross is None or amount_gross < Decimal(str(amount_min))):
        return False

    amount_max = filters.get("amount_max")
    if amount_max is not None and (amount_gross is None or amount_gross > Decimal(str(amount_max))):
        return False

    return True


async def _load_act_context(conn: AsyncConnection, act_id: uuid.UUID) -> dict[str, Any]:
    act_row = (await conn.execute(select(procurement_acts).where(procurement_acts.c.id == act_id))).first()
    cpv_rows = (
        await conn.execute(
            select(act_cpv_codes.c.cpv_code, act_cpv_codes.c.is_primary).where(act_cpv_codes.c.act_id == act_id)
        )
    ).all()
    location_rows = (
        await conn.execute(
            select(
                act_locations.c.nuts_code,
                act_locations.c.municipality_name,
                act_locations.c.place_text,
                act_locations.c.regional_unit_name,
                act_locations.c.region_name,
            ).where(
                act_locations.c.act_id == act_id,
            )
        )
    ).all()
    party_rows = (
        await conn.execute(
            select(act_parties.c.party_role, act_parties.c.entity_id).where(act_parties.c.act_id == act_id)
        )
    ).all()
    buyer_id = next(
        (str(r.entity_id) for r in party_rows if r.party_role in ("BUYER", "CONTRACTING_AUTHORITY")), None
    )
    supplier_id = next(
        (str(r.entity_id) for r in party_rows if r.party_role in ("SUPPLIER", "CONTRACTOR")), None
    )
    return {
        "cpv_codes": [row.cpv_code for row in cpv_rows],
        "main_cpv_codes": [row.cpv_code for row in cpv_rows if row.is_primary],
        "nuts_codes": [row.nuts_code for row in location_rows if row.nuts_code],
        "location_names": list(dict.fromkeys(
            value
            for row in location_rows
            for value in (
                row.municipality_name,
                row.place_text,
                row.regional_unit_name,
                row.region_name,
            )
            if value
        )),
        "buyer_id": buyer_id,
        "supplier_id": supplier_id,
        "amount_gross": act_row.amount_gross if act_row is not None else None,
        "title": act_row.title if act_row is not None else None,
    }


async def evaluate_and_fire(
    conn: AsyncConnection,
    *,
    act_upsert: ActUpsertResult,
    delivery_channel: DeliveryChannel,
) -> int:
    """Returns how many alert_events rows were actually inserted (newly
    fired, not deduplicated). Event type depends on the act's own
    `act_type` — see `_EVENT_TYPES_BY_ACT_TYPE` and the module docstring."""
    event = _act_event(act_upsert)
    if event is None:
        return 0
    event_type, change_payload = event

    context = await _load_act_context(conn, act_upsert.act_id)
    change_payload["title"] = context["title"]

    fired_count = await _fire_event(
        conn,
        delivery_channel=delivery_channel,
        event_type=event_type,
        canonical_object_type="procurement_acts",
        canonical_object_id=act_upsert.act_id,
        context=context,
        change_payload=change_payload,
    )
    await conn.commit()
    return fired_count


class AlertRuleCache:
    """The active alert rules of every workspace, read once and reused for
    each act of an ingestion run.

    Before, every act switched into each workspace in turn, loaded the act
    again and re-read that workspace's rules: about ten round trips per
    workspace per act, for thousands of acts a night. Now the rules are read
    once per run, the act is loaded once, matching happens here, and only
    the workspaces with a matching rule are entered to record and deliver.
    A rule made or changed during a run counts from the next run (the
    scheduler starts one per day of its window)."""

    def __init__(self) -> None:
        self._rules: list[Any] | None = None

    async def rules_for(self, conn: AsyncConnection, event_type: str) -> list[Any]:
        if self._rules is None:
            rules: list[Any] = []
            for tenant_id in await all_tenant_ids(conn):
                async with tenant_session(conn, tenant_id):
                    rules.extend(
                        (
                            await conn.execute(
                                select(alert_rules).where(
                                    # Explicit: the owner role bypasses RLS.
                                    alert_rules.c.tenant_id == tenant_id,
                                    alert_rules.c.is_active.is_(True),
                                )
                            )
                        ).all()
                    )
            if conn.in_transaction():
                await conn.commit()
            self._rules = rules
        return [rule for rule in self._rules if event_type in (rule.event_types or ())]


def _act_event(act_upsert: ActUpsertResult) -> tuple[str, dict[str, Any]] | None:
    """(event type, change payload) for an upserted act, or None when it is
    not an event: an act type without a §30.5 mapping (AWARD) or an update
    without a material change."""
    event_types = _EVENT_TYPES_BY_ACT_TYPE.get(act_upsert.act_type)
    if event_types is None:
        return None
    created_event, modified_event = event_types
    if act_upsert.is_new:
        return created_event, {"created": True}
    if act_upsert.changed_fields:
        return modified_event, {
            k: [str(old), str(new)] for k, (old, new) in act_upsert.changed_fields.items()
        }
    return None


async def evaluate_and_fire_all_tenants(
    conn: AsyncConnection,
    *,
    act_upsert: ActUpsertResult,
    delivery_channel: DeliveryChannel,
    rule_cache: AlertRuleCache | None = None,
) -> int:
    """Evaluate one shared procurement act against every isolated workspace.
    Pass one `rule_cache` for a whole run; without it the rules are read for
    this act alone."""
    event = _act_event(act_upsert)
    if event is None:
        return 0
    event_type, change_payload = event
    candidates = await (rule_cache or AlertRuleCache()).rules_for(conn, event_type)
    if not candidates:
        return 0

    context = await _load_act_context(conn, act_upsert.act_id)
    if conn.in_transaction():
        await conn.commit()
    change_payload = {**change_payload, "title": context["title"]}
    matching: dict[uuid.UUID, list[Any]] = {}
    for rule in candidates:
        if rule_matches(rule.filters or {}, context):
            matching.setdefault(rule.tenant_id, []).append(rule)

    fired = 0
    for tenant_id, rules in matching.items():
        async with tenant_session(conn, tenant_id):
            fired += await _fire_event(
                conn,
                delivery_channel=delivery_channel,
                event_type=event_type,
                canonical_object_type="procurement_acts",
                canonical_object_id=act_upsert.act_id,
                context=context,
                change_payload=change_payload,
                rules=rules,
            )
            await conn.commit()
    return fired


async def evaluate_company_status_change_and_fire(
    conn: AsyncConnection,
    *,
    entity_id: uuid.UUID,
    old_status: str | None,
    new_status: str | None,
    delivery_channel: DeliveryChannel,
) -> int:
    """`company.status_changed` (§30.5) — called from
    `connectors/khmdhs/cli.py` after `gemi/resolve.py::resolve_company_snapshot`
    writes a new snapshot; fires only when the status itself actually
    differs (a new snapshot can be written for other reasons — official
    name, registered office, ... — that aren't a status change). A
    brand-new company (`old_status is None`) is not a "change", so this is
    a no-op in that case too — there's nothing to compare against."""
    if old_status is None or new_status is None or old_status == new_status:
        return 0

    context = {"buyer_id": None, "supplier_id": str(entity_id), "cpv_codes": [], "amount_gross": None}
    change_payload = {"old_status": old_status, "new_status": new_status}

    fired_count = await _fire_event(
        conn,
        delivery_channel=delivery_channel,
        event_type="company.status_changed",
        canonical_object_type="entities",
        canonical_object_id=entity_id,
        context=context,
        change_payload=change_payload,
    )
    await conn.commit()
    return fired_count


async def evaluate_company_status_change_for_all_tenants(
    conn: AsyncConnection,
    *,
    entity_id: uuid.UUID,
    old_status: str | None,
    new_status: str | None,
    delivery_channel: DeliveryChannel,
) -> int:
    fired = 0
    for tenant_id in await all_tenant_ids(conn):
        async with tenant_session(conn, tenant_id):
            fired += await evaluate_company_status_change_and_fire(
                conn,
                entity_id=entity_id,
                old_status=old_status,
                new_status=new_status,
                delivery_channel=delivery_channel,
            )
    return fired


async def evaluate_buyer_new_procurement_and_fire(
    conn: AsyncConnection,
    *,
    process_id: uuid.UUID,
    buyer_entity_id: uuid.UUID,
    delivery_channel: DeliveryChannel,
) -> int:
    """`buyer.new_procurement` (§30.5) — called from `adamchain.py`'s
    process-*creation* branch only (a brand-new `procurement_processes`
    row for this buyer), never when an existing process is merely extended
    with another act. Filter matching only really uses `buyer_id` here —
    there's no CPV/amount/supplier yet for a process this new."""
    context = {"buyer_id": str(buyer_entity_id), "supplier_id": None, "cpv_codes": [], "amount_gross": None}
    change_payload = {"created": True}

    fired_count = await _fire_event(
        conn,
        delivery_channel=delivery_channel,
        event_type="buyer.new_procurement",
        canonical_object_type="procurement_processes",
        canonical_object_id=process_id,
        context=context,
        change_payload=change_payload,
    )
    await conn.commit()
    return fired_count


async def evaluate_buyer_new_procurement_for_all_tenants(
    conn: AsyncConnection,
    *,
    process_id: uuid.UUID,
    buyer_entity_id: uuid.UUID,
    delivery_channel: DeliveryChannel,
) -> int:
    fired = 0
    for tenant_id in await all_tenant_ids(conn):
        async with tenant_session(conn, tenant_id):
            fired += await evaluate_buyer_new_procurement_and_fire(
                conn,
                process_id=process_id,
                buyer_entity_id=buyer_entity_id,
                delivery_channel=delivery_channel,
            )
    return fired


async def evaluate_expiring_contracts_and_fire(
    conn: AsyncConnection,
    *,
    delivery_channel: DeliveryChannel,
    as_of: date,
    window_days: int = EXPIRING_CONTRACT_WINDOW_DAYS,
) -> int:
    """`contract.expiring` (§30.5) — the one event type in this module that
    is **not** triggered by an ingestion upsert: nothing here fires it
    automatically, it needs a periodic caller (a cron-like scheduler, none
    of which exists in this codebase yet — every other job here is a
    manual CLI invocation, and this is no different). Scans
    `procurement_acts` for currently-active CONTRACT acts whose `end_date`
    falls within `[as_of, as_of + window_days]` — each qualifying contract
    fires at most once per day (`material_change_hash` includes `as_of`,
    so re-running this scan daily against the same still-expiring contract
    produces a new, distinct event each day rather than one that's
    deduplicated away — a contract 25 days from expiry is worth a fresh
    reminder closer to the deadline, not silence after the first alert)."""
    window_end = as_of + timedelta(days=window_days)

    rows = (
        await conn.execute(
            select(procurement_acts).where(
                procurement_acts.c.act_type == "CONTRACT",
                procurement_acts.c.is_current.is_(True),
                procurement_acts.c.end_date.is_not(None),
                procurement_acts.c.end_date >= as_of,
                procurement_acts.c.end_date <= window_end,
            )
        )
    ).all()

    total_fired = 0
    for act_row in rows:
        context = await _load_act_context(conn, act_row.id)
        change_payload = {
            "title": context["title"],
            "end_date": act_row.end_date.isoformat(),
            "as_of": as_of.isoformat(),
        }
        total_fired += await _fire_event(
            conn,
            delivery_channel=delivery_channel,
            event_type="contract.expiring",
            canonical_object_type="procurement_acts",
            canonical_object_id=act_row.id,
            context=context,
            change_payload=change_payload,
        )

    await conn.commit()
    return total_fired
