"""Framework-agreement materialization and route-to-market scoring."""

from __future__ import annotations

import json
import re
import unicodedata
import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection


FRAMEWORK_AGREEMENT = "FRAMEWORK_AGREEMENT"
CALL_OFF = "CALL_OFF"
STANDARD_AGREEMENT = "STANDARD"


def _normalize_framework_text(value: Any) -> str:
    decomposed = unicodedata.normalize("NFD", str(value or "").casefold())
    accentless = "".join(
        character
        for character in decomposed
        if unicodedata.category(character) != "Mn"
    )
    return re.sub(r"[^a-z0-9α-ω]+", " ", accentless.replace("ς", "σ")).strip()


def _flatten_values(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [item for nested in value.values() for item in _flatten_values(nested)]
    if isinstance(value, (list, tuple)):
        return [item for nested in value for item in _flatten_values(nested)]
    return [str(value)] if value is not None else []


def framework_payload_paths(payload_uri: str, raw_root: Path | None) -> list[Path]:
    """Return local candidates for absolute and historical `raw/...` URIs."""
    if payload_uri.startswith("file://"):
        payload_uri = payload_uri[7:]
    if "://" in payload_uri:
        return []
    path = Path(payload_uri)
    candidates = [path]
    if raw_root is not None and not path.is_absolute():
        candidates.append(raw_root / path)
        parts = path.parts
        if raw_root.name in parts:
            raw_index = len(parts) - 1 - tuple(reversed(parts)).index(raw_root.name)
            candidates.append(raw_root.joinpath(*parts[raw_index + 1 :]))
    return list(dict.fromkeys(candidate.resolve() for candidate in candidates))


def classify_agreement_type(
    raw: dict[str, Any],
    *,
    title: str | None = None,
    act_type: str | None = None,
) -> str:
    """Classify framework agreements from source evidence, keeping call-offs distinct."""
    normalized_title = _normalize_framework_text(title or raw.get("title"))
    centralized_market = " ".join(
        _normalize_framework_text(value)
        for value in _flatten_values(raw.get("centralizedMarkets"))
    )
    # BT-768 identifies a contract awarded within an existing framework.
    # It must not be promoted to a new framework parent by BT-765 or its title.
    if any(
        value.strip().casefold() in {"true", "1"}
        for value in _flatten_values(raw.get("contract-framework-agreement"))
    ):
        return CALL_OFF

    ted_values = [
        value.strip().casefold()
        for key in (
            "framework-agreement-lot",
            "framework-agreement-part",
            "framework-agreement",
            "frameworkAgreement",
            "techniques",
            "technique",
            "contracting-technique",
        )
        for value in _flatten_values(raw.get(key))
    ]
    # BT-765 is a codelist, not the English label used by older fixtures.
    ted_framework = bool({"fa-mix", "fa-w-rc", "fa-wo-rc"}.intersection(ted_values))
    ted_techniques = " ".join(_normalize_framework_text(value) for value in ted_values)
    explicit_framework = ted_framework or any(
        marker in f"{centralized_market} {ted_techniques}"
        for marker in ("agreement framework", "framework agreement", "συμφωνια πλαισιο")
    )
    title_framework = bool(
        re.search(r"\bσυμφωνια\s+πλαισιο\b", normalized_title)
        or re.search(r"\bframework\s+agreement\b", normalized_title)
        or re.search(r"\b(?:single|multi)\s+(?:party|supplier)\s+framework\b", normalized_title)
    )
    if not explicit_framework and not title_framework:
        return STANDARD_AGREEMENT

    # A payment can carry the framework marker inherited from its contract,
    # but it is execution evidence and can never be the framework itself.
    if str(act_type or "").upper() == "PAYMENT":
        return CALL_OFF

    assigned_contract = " ".join(
        _normalize_framework_text(value)
        for value in _flatten_values(raw.get("assignedContract"))
    )
    is_call_off = (
        "ναι" in assigned_contract.split()
        or "yes" in assigned_contract.split()
        or bool(re.search(r"\bεκτελεστικ\w*\b", normalized_title))
        or bool(re.search(r"\bcall\s+off\b", normalized_title))
    )
    return CALL_OFF if is_call_off else FRAMEWORK_AGREEMENT


async def backfill_framework_classifications(
    conn: AsyncConnection,
    *,
    raw_root: str | Path | None = None,
    batch_size: int = 2_000,
) -> dict[str, int]:
    """Recover agreement types from retained raw payloads and safe title evidence."""
    from packages.domain.tables import procurement_acts, source_records

    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    counts = {FRAMEWORK_AGREEMENT: 0, CALL_OFF: 0, "unreadable": 0}
    root = Path(raw_root).resolve() if raw_root else None
    last_id: uuid.UUID | None = None
    while True:
        query = (
            sa.select(
                procurement_acts.c.id,
                procurement_acts.c.act_type,
                procurement_acts.c.title,
                procurement_acts.c.amount_net,
                source_records.c.payload_uri,
            )
            .join(source_records, source_records.c.id == procurement_acts.c.source_record_id)
            .where(
                procurement_acts.c.is_current.is_(True),
                procurement_acts.c.agreement_type == STANDARD_AGREEMENT,
                source_records.c.source_system.in_(("KHMDHS", "TED")),
                procurement_acts.c.act_type.in_((
                    "REQUEST", "APPROVED_REQUEST", "NOTICE", "AWARD",
                    "CONTRACT", "PAYMENT", "TED_NOTICE",
                )),
            )
            .order_by(procurement_acts.c.id)
            .limit(batch_size)
        )
        if last_id is not None:
            query = query.where(procurement_acts.c.id > last_id)
        rows = (await conn.execute(query)).all()
        if not rows:
            break
        pending: list[dict[str, Any]] = []
        for row in rows:
            raw: dict[str, Any] = {}
            try:
                payload_path = next(
                    path
                    for path in framework_payload_paths(row.payload_uri, root)
                    if path.exists()
                )
                raw_value = json.loads(payload_path.read_text(encoding="utf-8"))
                if isinstance(raw_value, dict):
                    raw = raw_value
            except (OSError, StopIteration, json.JSONDecodeError):
                counts["unreadable"] += 1
            agreement_type = classify_agreement_type(
                raw,
                title=row.title,
                act_type=row.act_type,
            )
            if agreement_type == STANDARD_AGREEMENT:
                continue
            pending.append({
                "act_id": row.id,
                "agreement_type": agreement_type,
                "framework_ceiling_amount": (
                    row.amount_net if agreement_type == FRAMEWORK_AGREEMENT else None
                ),
            })
            counts[agreement_type] += 1
        if pending:
            await _apply_framework_classification_batch(conn, pending)
        last_id = rows[-1].id
    return counts


async def _apply_framework_classification_batch(
    conn: AsyncConnection,
    rows: list[dict[str, Any]],
) -> None:
    statement = sa.text(
        """
        UPDATE procurement_acts AS act
        SET agreement_type = incoming.agreement_type,
            framework_ceiling_amount = COALESCE(
                act.framework_ceiling_amount,
                incoming.framework_ceiling_amount
            ),
            updated_at = now()
        FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS incoming(
            act_id uuid,
            agreement_type text,
            framework_ceiling_amount numeric
        )
        WHERE act.id = incoming.act_id
        """
    )
    await conn.execute(statement, {"rows": json.dumps(rows, default=str)})


def framework_window_status(
    valid_until: date | None,
    *,
    today: date,
    reopening_days: int = 180,
) -> str:
    if valid_until is None:
        return "UNKNOWN"
    days = (valid_until - today).days
    if days < 0:
        return "EXPIRED"
    if days <= reopening_days:
        return "REOPENING"
    return "ACTIVE"


def framework_relevance_score(
    *,
    cpv_codes: list[str],
    profile_cpv_prefixes: list[str],
    realized_spend: Decimal | float | int,
    ceiling_amount: Decimal | float | int | None,
    status: str,
) -> float:
    normalized = [code.split("-", 1)[0].strip() for code in cpv_codes if code.strip()]
    prefixes = [prefix.split("-", 1)[0].strip() for prefix in profile_cpv_prefixes if prefix.strip()]
    cpv_fit = 1.0 if not prefixes else max(
        (len(prefix) / 8 for prefix in prefixes if any(code.startswith(prefix) for code in normalized)),
        default=0.0,
    )
    ceiling = float(ceiling_amount or 0)
    utilization = min(1.0, float(realized_spend or 0) / ceiling) if ceiling > 0 else 0.0
    lifecycle = {"REOPENING": 1.0, "ACTIVE": 0.75, "UNKNOWN": 0.4, "EXPIRED": 0.05}.get(status, 0.2)
    return round(100 * (0.65 * cpv_fit + 0.2 * lifecycle + 0.15 * utilization), 2)


async def refresh_framework_memberships(conn: AsyncConnection) -> int:
    """Materialize suppliers explicitly published on framework agreement acts."""
    from packages.domain.tables import (
        act_parties,
        framework_supplier_memberships,
        procurement_acts,
    )

    rows = (
        await conn.execute(
            sa.select(
                procurement_acts.c.id.label("framework_act_id"),
                procurement_acts.c.start_date,
                procurement_acts.c.end_date,
                procurement_acts.c.source_record_id,
                procurement_acts.c.observed_at
                if "observed_at" in procurement_acts.c
                else procurement_acts.c.updated_at,
                act_parties.c.entity_id,
                act_parties.c.lot_id,
                act_parties.c.amount,
            )
            .select_from(
                procurement_acts.join(
                    act_parties,
                    act_parties.c.act_id == procurement_acts.c.id,
                )
            )
            .where(
                procurement_acts.c.agreement_type == "FRAMEWORK_AGREEMENT",
                act_parties.c.party_role.in_(("SUPPLIER", "CONTRACTOR", "CONSORTIUM_MEMBER")),
            )
        )
    ).all()
    for row in rows:
        lot_identifier = str(row.lot_id) if row.lot_id else None
        statement = pg_insert(framework_supplier_memberships).values(
            id=uuid.uuid4(),
            framework_act_id=row.framework_act_id,
            supplier_entity_id=row.entity_id,
            lot_identifier=lot_identifier,
            membership_status=(
                "EXPIRED" if row.end_date and row.end_date < date.today() else "ACTIVE"
            ),
            awarded_value=row.amount,
            valid_from=row.start_date,
            valid_until=row.end_date,
            source_record_id=row.source_record_id,
            evidence={"party_role": "published_on_framework_act"},
            observed_at=row.updated_at,
        )
        await conn.execute(
            statement.on_conflict_do_update(
                index_elements=[
                    framework_supplier_memberships.c.framework_act_id,
                    framework_supplier_memberships.c.supplier_entity_id,
                    sa.literal_column("COALESCE(lot_identifier, ''::text)"),
                ],
                set_={
                    "membership_status": statement.excluded.membership_status,
                    "awarded_value": statement.excluded.awarded_value,
                    "valid_from": statement.excluded.valid_from,
                    "valid_until": statement.excluded.valid_until,
                    "source_record_id": statement.excluded.source_record_id,
                    "evidence": statement.excluded.evidence,
                    "observed_at": statement.excluded.observed_at,
                },
            )
        )
    return len(rows)
