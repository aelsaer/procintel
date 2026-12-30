"""Readable alert text shared by the email, Slack and Teams channels.

Payloads are machine-shaped (changed fields as ``[old, new]`` pairs, digest
event lists, ISO timestamps). This module turns them into a subject, a few
labelled facts and an item list that each channel renders in its own format,
so no channel ever shows a raw Python or JSON dump to a person.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

EVENT_LABELS = {
    "opportunity.created": "New opportunity",
    "opportunity.updated": "Opportunity updated",
    "contract.created": "New contract",
    "contract.modified": "Contract modified",
    "contract.expiring": "Contract expiring",
    "framework.expiring": "Framework agreement expiring",
    "payment.detected": "Payment detected",
    "company.status_changed": "Company status changed",
    "buyer.new_procurement": "New procurement by a watched buyer",
    "tender.changed": "Αλλαγή σε διαγωνισμό που παρακολουθείτε",
    "alert.digest": "Alert digest",
}

SCHEDULE_LABELS = {"DAILY_DIGEST": "Daily digest", "WEEKLY_DIGEST": "Weekly digest"}

# Fields shown elsewhere in the message, or only useful to machines.
_HIDDEN_FACTS = {"title", "created", "object_id"}
_MAX_VALUE_LENGTH = 300


@dataclass(frozen=True)
class AlertMessage:
    subject: str
    heading: str
    summary: str | None = None
    facts: list[tuple[str, str]] = field(default_factory=list)
    items: list[tuple[str, str]] = field(default_factory=list)
    footnote: str | None = None
    link: str | None = None

    def as_text(self) -> str:
        lines = [self.heading]
        if self.summary:
            lines.append(self.summary)
        if self.facts:
            lines.append("")
            lines.extend(f"{label}: {value}" for label, value in self.facts)
        if self.items:
            lines.append("")
            for index, (title, detail) in enumerate(self.items, start=1):
                lines.append(f"{index}. {title}")
                if detail:
                    lines.append(f"   {detail}")
        if self.footnote:
            lines.extend(["", self.footnote])
        if self.link:
            lines.extend(["", f"Open ProcIntel: {self.link}"])
        return "\n".join(lines)


def event_label(event_type: str) -> str:
    return EVENT_LABELS.get(event_type) or event_type.replace(".", " ").replace("_", " ").capitalize()


def _field_label(key: str) -> str:
    return key.replace("_", " ").replace("-", " ").strip().capitalize() or key


def _format_time(value: Any) -> str:
    if not value:
        return ""
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return str(value)
    return parsed.strftime("%Y-%m-%d %H:%M") if (parsed.hour or parsed.minute) else parsed.strftime("%Y-%m-%d")


def _format_value(value: Any) -> str:
    if isinstance(value, (list, tuple)) and len(value) == 2 and all(
        item is None or isinstance(item, (str, int, float)) for item in value
    ):
        old, new = value
        text = f"{old if old not in (None, '') else '(empty)'} → {new if new not in (None, '') else '(empty)'}"
    elif isinstance(value, (list, tuple)) and all(isinstance(item, (str, int, float)) for item in value):
        text = ", ".join(str(item) for item in value)
    elif isinstance(value, (dict, list, tuple)):
        text = json.dumps(value, ensure_ascii=False, default=str)
    elif isinstance(value, bool):
        text = "Yes" if value else "No"
    else:
        text = str(value)
    return text if len(text) <= _MAX_VALUE_LENGTH else text[: _MAX_VALUE_LENGTH - 1] + "…"


def _app_link() -> str | None:
    origin = (os.environ.get("PROCINTEL_WEB_ORIGIN") or "").strip().rstrip("/")
    return f"{origin}/" if origin.startswith(("https://", "http://")) else None


def _tender_link(process_id: Any) -> str | None:
    origin = _app_link()
    return f"{origin}processes/{process_id}" if origin and process_id else None


def _format_tracked(payload: dict[str, Any]) -> AlertMessage:
    """A change to a tender the owner tracks (services/alerts/tracked.py), in Greek like the app."""
    label = EVENT_LABELS["tender.changed"]
    title = str(payload.get("title") or "").strip()
    facts = []
    if payload.get("on"):
        try:
            facts.append(("Ημερομηνία", datetime.fromisoformat(str(payload["on"])).strftime("%d/%m/%Y")))
        except ValueError:
            pass
    if payload.get("adam"):
        facts.append(("ΑΔΑΜ", _format_value(payload["adam"])))
    if payload.get("url"):
        facts.append(("Επίσημη εγγραφή", _format_value(payload["url"])))
    return AlertMessage(
        subject=f"[ProcIntel] {label}: {title}" if title else f"[ProcIntel] {label}",
        heading=title or label,
        summary=_format_value(payload.get("text") or label),
        facts=facts,
        link=_tender_link(payload.get("process_id")) or _app_link(),
    )


def format_alert(*, event_type: str, payload: dict[str, Any]) -> AlertMessage:
    if event_type == "alert.digest":
        return _format_digest(payload)
    if event_type == "tender.changed":
        return _format_tracked(payload)
    label = event_label(event_type)
    title = str(payload.get("title") or "").strip()
    facts = [
        (_field_label(key), _format_value(value))
        for key, value in sorted(payload.items())
        if key not in _HIDDEN_FACTS and value not in (None, "", [], {})
    ]
    return AlertMessage(
        subject=f"[ProcIntel] {label}: {title}" if title else f"[ProcIntel] {label}",
        heading=title or label,
        summary=label if title else None,
        facts=facts,
        link=_app_link(),
    )


def _format_digest(payload: dict[str, Any]) -> AlertMessage:
    rule_name = str(payload.get("rule_name") or "Alert rule")
    count = int(payload.get("event_count") or 0)
    events = [event for event in payload.get("events") or [] if isinstance(event, dict)]
    schedule = SCHEDULE_LABELS.get(str(payload.get("schedule")), "Digest")
    period = " – ".join(
        part for part in (_format_time(payload.get("period_started_at")), _format_time(payload.get("period_ended_at"))) if part
    )
    noun = "alert" if count == 1 else "alerts"
    items = [
        (
            str(event.get("title") or "Untitled record"),
            " · ".join(
                part
                for part in (event_label(str(event.get("event_type") or "")), _format_time(event.get("triggered_at")))
                if part
            ),
        )
        for event in reversed(events)
    ]
    return AlertMessage(
        subject=f"[ProcIntel] {rule_name}: {count} new {noun}",
        heading=f"{rule_name}: {count} new {noun}",
        summary=f"{schedule}, {period}" if period else schedule,
        items=items,
        footnote=f"Showing the latest {len(items)} of {count}." if count > len(items) else None,
        link=_app_link(),
    )
