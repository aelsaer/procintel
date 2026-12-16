"""Deliver due bid reminders in-app, by email (SMTP or a relay) or by signed webhook."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import smtplib
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.domain.tables import (
    bid_reminders,
    bid_requirements,
    bid_tasks,
    bid_workspaces,
    users,
)
from packages.tenancy import all_tenant_ids, tenant_session
from services.alerts.email_delivery import SmtpConfig, _is_permanent_rejection, _send_sync, is_valid_email_address

MAX_ATTEMPTS = 8
LEASE_TIMEOUT = timedelta(minutes=15)
RETRY_BASE_SECONDS = 60
RETRY_CAP_SECONDS = 6 * 60 * 60


def _reminder_payload(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "reminder_id": str(row["id"]),
        "tenant_id": str(row["tenant_id"]),
        "process_id": str(row["process_id"]),
        "recipient": row["recipient_email"],
        "task": row["task_title"],
        "requirement": row["requirement_title"],
        "remind_at": row["remind_at"].isoformat(),
    }


async def _post_webhook(http_client: httpx.AsyncClient, url: str, row: dict[str, Any]) -> tuple[bool, str | None]:
    body = json.dumps(_reminder_payload(row), sort_keys=True).encode("utf-8")
    headers = {"Content-Type": "application/json", "X-Procintel-Idempotency-Key": str(row["id"])}
    secret = os.environ.get("BID_REMINDER_WEBHOOK_SECRET")
    if secret:
        # Same scheme as alert webhooks: HMAC-SHA256 of the exact body.
        signature = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        headers["X-Procintel-Signature"] = f"sha256={signature}"
    try:
        async with http_client.stream(
            "POST", url, content=body, headers=headers, follow_redirects=False
        ) as response:
            if 200 <= response.status_code < 300:
                return True, None
            return False, f"Reminder endpoint returned {response.status_code}"
    except httpx.HTTPError as exc:
        return False, f"{type(exc).__name__}: reminder endpoint unreachable"


def _reminder_email(row: dict[str, Any]) -> tuple[str, str]:
    subject_item = row["task_title"] or row["requirement_title"] or "your bid"
    lines = [f"Reminder: {subject_item}", "", f"Due for attention: {row['remind_at']:%Y-%m-%d %H:%M} UTC"]
    if row["task_title"]:
        lines.append(f"Task: {row['task_title']}")
    if row["requirement_title"]:
        lines.append(f"Requirement: {row['requirement_title']}")
    origin = (os.environ.get("PROCINTEL_WEB_ORIGIN") or "").strip().rstrip("/")
    if origin.startswith(("https://", "http://")):
        lines.extend(["", f"Open the bid: {origin}/processes/{row['process_id']}"])
    return f"[ProcIntel] Bid reminder: {subject_item}", "\n".join(lines)


async def _send_email(row: dict[str, Any]) -> tuple[bool, bool, str | None]:
    recipient = row["recipient_email"]
    if not recipient or not is_valid_email_address(recipient):
        return False, True, "Reminder has no valid recipient email address"
    try:
        config = SmtpConfig.from_env()
    except RuntimeError:
        return False, True, "EMAIL reminder delivery is not configured"
    subject, body = _reminder_email(row)
    try:
        await asyncio.to_thread(_send_sync, config, to_address=recipient, subject=subject, body=body)
    except (smtplib.SMTPException, OSError) as exc:
        return False, _is_permanent_rejection(exc), f"{type(exc).__name__}: email delivery failed"
    return True, False, None


async def _deliver_external(
    http_client: httpx.AsyncClient, channel: str, row: dict[str, Any]
) -> tuple[bool, bool, str | None]:
    """Return (delivered, terminal, error message) for an EMAIL or WEBHOOK reminder.

    EMAIL goes to BID_REMINDER_EMAIL_WEBHOOK_URL when an email relay is
    configured, and otherwise straight to the assignee through the same SMTP
    settings as alert emails."""
    if channel == "EMAIL":
        relay = os.environ.get("BID_REMINDER_EMAIL_WEBHOOK_URL")
        if not relay:
            return await _send_email(row)
        delivered, error = await _post_webhook(http_client, relay, row)
        return delivered, False, error
    url = os.environ.get("BID_REMINDER_WEBHOOK_URL")
    if not url:
        return False, True, f"{channel} reminder delivery is not configured"
    delivered, error = await _post_webhook(http_client, url, row)
    return delivered, False, error


def _next_retry_at(now: datetime, attempt_count: int) -> datetime:
    delay = min(
        RETRY_BASE_SECONDS * (2 ** max(attempt_count - 1, 0)),
        RETRY_CAP_SECONDS,
    )
    return now + timedelta(seconds=delay)


async def deliver_due_reminders(
    conn: AsyncConnection,
    http_client: httpx.AsyncClient,
    *,
    limit: int = 500,
    now: datetime | None = None,
) -> dict[str, int]:
    now = now or datetime.now(timezone.utc)
    counts = {"processed": 0, "sent": 0, "failed": 0}
    for tenant_id in await all_tenant_ids(conn):
        async with tenant_session(conn, tenant_id):
            await conn.execute(
                bid_reminders.update()
                .where(
                    bid_reminders.c.tenant_id == tenant_id,
                    bid_reminders.c.status == "DELIVERING",
                    sa.or_(
                        bid_reminders.c.last_attempt_at.is_(None),
                        bid_reminders.c.last_attempt_at < now - LEASE_TIMEOUT,
                    ),
                )
                .values(
                    status="PENDING",
                    next_retry_at=now,
                    last_error={"message": "Recovered stale delivery lease"},
                )
            )
            candidate_ids = (
                sa.select(bid_reminders.c.id)
                .where(
                    bid_reminders.c.tenant_id == tenant_id,
                    bid_reminders.c.status == "PENDING",
                    bid_reminders.c.remind_at <= now,
                    sa.or_(
                        bid_reminders.c.next_retry_at.is_(None),
                        bid_reminders.c.next_retry_at <= now,
                    ),
                    bid_reminders.c.attempt_count < MAX_ATTEMPTS,
                )
                .order_by(bid_reminders.c.remind_at)
                .limit(max(0, limit - counts["processed"]))
                .with_for_update(skip_locked=True)
            )
            claimed = (
                await conn.execute(
                    bid_reminders.update()
                    .where(bid_reminders.c.id.in_(candidate_ids))
                    .values(
                        status="DELIVERING",
                        attempt_count=bid_reminders.c.attempt_count + 1,
                        last_attempt_at=now,
                        next_retry_at=None,
                        last_error=None,
                    )
                    .returning(bid_reminders.c.id)
                )
            ).scalars().all()
            await conn.commit()
            if not claimed:
                continue
            rows = (
                await conn.execute(
                    sa.select(
                        bid_reminders,
                        bid_workspaces.c.process_id,
                        bid_tasks.c.title.label("task_title"),
                        bid_requirements.c.title.label("requirement_title"),
                        users.c.email.label("recipient_email"),
                    )
                    .join(
                        bid_workspaces,
                        bid_workspaces.c.id == bid_reminders.c.bid_workspace_id,
                    )
                    .outerjoin(bid_tasks, bid_tasks.c.id == bid_reminders.c.task_id)
                    .outerjoin(
                        bid_requirements,
                        bid_requirements.c.id == bid_reminders.c.requirement_id,
                    )
                    .outerjoin(users, users.c.id == bid_reminders.c.assigned_user_id)
                    .where(bid_reminders.c.id.in_(claimed))
                )
            ).mappings().all()
            for row in rows:
                counts["processed"] += 1
                channel = row["channel"]
                delivered = channel == "IN_APP"
                terminal = False
                error_message: str | None = None
                if channel != "IN_APP":
                    delivered, terminal, error_message = await _deliver_external(
                        http_client, channel, dict(row)
                    )

                if delivered:
                    values = {
                        "status": "SENT",
                        "sent_at": now,
                        "next_retry_at": None,
                        "last_error": None,
                    }
                    counts["sent"] += 1
                else:
                    terminal = terminal or row["attempt_count"] >= MAX_ATTEMPTS
                    values = {
                        "status": "FAILED" if terminal else "PENDING",
                        "sent_at": None,
                        "next_retry_at": (
                            None
                            if terminal
                            else _next_retry_at(now, row["attempt_count"])
                        ),
                        "last_error": {"message": error_message or "Reminder delivery failed"},
                    }
                    counts["failed"] += 1
                await conn.execute(
                    bid_reminders.update()
                    .where(
                        bid_reminders.c.id == row["id"],
                        bid_reminders.c.status == "DELIVERING",
                        bid_reminders.c.last_attempt_at == now,
                    )
                    .values(**values)
                )
                await conn.commit()
        if counts["processed"] >= limit:
            break
    return counts
