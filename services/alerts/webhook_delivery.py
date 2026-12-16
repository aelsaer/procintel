"""WEBHOOK/TEAMS/SLACK delivery — description.txt §30.5's envelope
requirement (event ID, idempotency key, timestamp, tenant ID, retry
policy, signature) plus retry/idempotency-key handling against the
`webhook_deliveries` table.

All three channel types share one delivery+retry mechanism
(`_deliver_and_record`/`retry_pending_deliveries`) and differ only in how
the outbound body is shaped: a generic signed JSON envelope for WEBHOOK,
an Adaptive Card for TEAMS (Workflows webhooks), Slack's `text` shape for
SLACK. Teams/Slack incoming webhooks don't verify signatures
themselves, but the `webhook_deliveries.signature` column is still
populated the same way for all three — useful for audit, and for any
webhook receiver Teams/Slack-shaped payloads later get proxied through.

Exponential backoff: 60s * 2^attempt_count, capped at 6h, up to
`MAX_ATTEMPTS` before giving up (`status='FAILED'`). The first delivery
attempt happens synchronously inside `deliver()` (best-effort, so a
healthy endpoint gets its event immediately); `retry_pending_deliveries()`
is a separate sweep (called from the orchestration scheduler or its own
CLI) that retries whatever's still `PENDING` and due.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.domain.tables import alert_delivery_targets, webhook_deliveries
from packages.network_safety import pin_public_http_url

from .formatting import format_alert

MAX_ATTEMPTS = 8
BACKOFF_BASE_SECONDS = 60
BACKOFF_CAP_SECONDS = 6 * 3600
DELIVERY_LEASE_TIMEOUT = timedelta(minutes=15)


def _next_retry_at(now: datetime, attempt_count: int) -> datetime:
    delay = min(BACKOFF_BASE_SECONDS * (2**attempt_count), BACKOFF_CAP_SECONDS)
    return now + timedelta(seconds=delay)


def _sign(secret: str | None, body: bytes) -> str:
    if not secret:
        return ""
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def build_webhook_envelope(
    *,
    alert_event_id: uuid.UUID,
    idempotency_key: str,
    tenant_id: uuid.UUID,
    event_type: str,
    payload: dict[str, Any],
    timestamp: datetime,
) -> dict[str, Any]:
    return {
        "event_id": str(alert_event_id),
        "idempotency_key": idempotency_key,
        "timestamp": timestamp.isoformat(),
        "tenant_id": str(tenant_id),
        "event_type": event_type,
        "payload": payload,
        "retry_policy": {
            "max_attempts": MAX_ATTEMPTS,
            "backoff": "exponential",
            "base_seconds": BACKOFF_BASE_SECONDS,
            "cap_seconds": BACKOFF_CAP_SECONDS,
        },
    }


def build_teams_card(*, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Adaptive Card in the `message`/`attachments` envelope.

    Microsoft is retiring Office 365 connectors (which took the legacy
    MessageCard format) in favour of Teams Workflows webhooks, which only
    render Adaptive Cards. Both accept this envelope."""
    message = format_alert(event_type=event_type, payload=payload)
    body: list[dict[str, Any]] = [
        {"type": "TextBlock", "text": message.heading, "weight": "Bolder", "size": "Medium", "wrap": True},
    ]
    if message.summary:
        body.append({"type": "TextBlock", "text": message.summary, "isSubtle": True, "spacing": "None", "wrap": True})
    if message.facts:
        body.append({
            "type": "FactSet",
            "facts": [{"title": label, "value": value} for label, value in message.facts],
        })
    for title, detail in message.items:
        body.append({"type": "TextBlock", "text": title, "weight": "Bolder", "wrap": True, "spacing": "Medium"})
        if detail:
            body.append({"type": "TextBlock", "text": detail, "isSubtle": True, "spacing": "None", "wrap": True})
    if message.footnote:
        body.append({"type": "TextBlock", "text": message.footnote, "isSubtle": True, "wrap": True})
    card: dict[str, Any] = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.4",
        "body": body,
    }
    if message.link:
        card["actions"] = [{"type": "Action.OpenUrl", "title": "Open ProcIntel", "url": message.link}]
    return {
        "type": "message",
        "summary": message.subject,
        "attachments": [
            {"contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None, "content": card}
        ],
    }


def build_slack_message(*, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    message = format_alert(event_type=event_type, payload=payload)
    return {"text": message.as_text()}


def _build_body(
    *,
    channel_type: str,
    alert_event_id: uuid.UUID,
    idempotency_key: str,
    tenant_id: uuid.UUID,
    event_type: str,
    payload: dict[str, Any],
    timestamp: datetime,
) -> dict[str, Any]:
    if channel_type == "TEAMS":
        return build_teams_card(event_type=event_type, payload=payload)
    if channel_type == "SLACK":
        return build_slack_message(event_type=event_type, payload=payload)
    return build_webhook_envelope(
        alert_event_id=alert_event_id,
        idempotency_key=idempotency_key,
        tenant_id=tenant_id,
        event_type=event_type,
        payload=payload,
        timestamp=timestamp,
    )


async def _attempt_delivery(
    http_client: httpx.AsyncClient,
    *,
    url: str,
    body: dict[str, Any],
    secret: str | None,
    allow_test_hosts: bool = False,
) -> int:
    destination = await pin_public_http_url(url, allow_test_hosts=allow_test_hosts)
    body_bytes = json.dumps(body, sort_keys=True).encode("utf-8")
    headers = {"Content-Type": "application/json", **destination.headers}
    signature = _sign(secret, body_bytes)
    if signature:
        headers["X-Procintel-Signature"] = f"sha256={signature}"
    async with http_client.stream(
        "POST",
        destination.url,
        content=body_bytes,
        headers=headers,
        extensions=destination.extensions,
        follow_redirects=False,
    ) as response:
        return response.status_code


class WebhookLikeDeliveryChannel:
    """Shared implementation for WEBHOOK/TEAMS/SLACK — pass the
    `channel_type` this instance handles. Each fans out to every active
    `alert_delivery_targets` row of that type for the firing rule."""

    def __init__(
        self,
        channel_type: str,
        http_client: httpx.AsyncClient | None = None,
        *,
        allow_test_hosts: bool = False,
    ) -> None:
        if channel_type not in ("WEBHOOK", "TEAMS", "SLACK"):
            raise ValueError(f"unsupported channel_type: {channel_type!r}")
        self._channel_type = channel_type
        self._http = http_client or httpx.AsyncClient(timeout=10.0)
        self._owns_client = http_client is None
        self._allow_test_hosts = allow_test_hosts

    async def aclose(self) -> None:
        if self._owns_client:
            await self._http.aclose()

    async def deliver(
        self,
        conn: AsyncConnection,
        *,
        alert_rule_id: uuid.UUID,
        tenant_id: uuid.UUID,
        alert_event_id: uuid.UUID,
        event_type: str,
        payload: dict[str, Any],
    ) -> None:
        targets = (
            await conn.execute(
                select(alert_delivery_targets).where(
                    alert_delivery_targets.c.alert_rule_id == alert_rule_id,
                    alert_delivery_targets.c.channel_type == self._channel_type,
                    alert_delivery_targets.c.is_active.is_(True),
                )
            )
        ).all()

        for target in targets:
            now = datetime.now(timezone.utc)
            idempotency_key = f"{alert_event_id}:{target.id}"
            body = _build_body(
                channel_type=self._channel_type,
                alert_event_id=alert_event_id,
                idempotency_key=idempotency_key,
                tenant_id=tenant_id,
                event_type=event_type,
                payload=payload,
                timestamp=now,
            )
            body_bytes = json.dumps(body, sort_keys=True).encode("utf-8")
            signature = _sign(target.secret, body_bytes)

            delivery_id = uuid.uuid4()
            insert_stmt = (
                pg_insert(webhook_deliveries)
                .values(
                    id=delivery_id,
                    alert_event_id=alert_event_id,
                    tenant_id=tenant_id,
                    endpoint_url=target.target,
                    idempotency_key=idempotency_key,
                    signature=signature,
                    request_body=body_bytes.decode("utf-8"),
                    status="DELIVERING",
                    last_attempt_at=now,
                )
                .on_conflict_do_nothing(index_elements=["tenant_id", "idempotency_key"])
                .returning(webhook_deliveries.c.id)
            )
            inserted = (await conn.execute(insert_stmt)).first()
            if inserted is None:
                continue  # already recorded (deliver() called twice for the same event) — don't double-send
            await conn.commit()

            try:
                status_code = await _attempt_delivery(
                    self._http,
                    url=target.target,
                    body=body,
                    secret=target.secret,
                    allow_test_hosts=self._allow_test_hosts,
                )
                succeeded = 200 <= status_code < 300
            except (httpx.HTTPError, ValueError):
                succeeded = False
                status_code = None

            if succeeded:
                await conn.execute(
                    webhook_deliveries.update()
                    .where(webhook_deliveries.c.id == delivery_id)
                    .values(
                        status="DELIVERED",
                        attempt_count=1,
                        last_attempt_at=now,
                        response_status=status_code,
                        next_retry_at=None,
                        last_error=None,
                    )
                )
            else:
                await conn.execute(
                    webhook_deliveries.update()
                    .where(webhook_deliveries.c.id == delivery_id)
                    .values(
                        status="PENDING",
                        attempt_count=1,
                        last_attempt_at=now,
                        next_retry_at=_next_retry_at(now, 1),
                        response_status=status_code,
                        last_error={"message": "Initial delivery failed"},
                    )
                )
            await conn.commit()


async def retry_pending_deliveries(
    conn: AsyncConnection,
    http_client: httpx.AsyncClient,
    *,
    now: datetime | None = None,
    limit: int = 100,
    allow_test_hosts: bool = False,
) -> int:
    """Lease and retry a bounded batch of due `webhook_deliveries` rows.
    Interrupted `DELIVERING` leases are recovered after fifteen minutes.
    Returns how many rows were retried.
    Doesn't know or care which channel type produced the row — the
    envelope/signature/idempotency-key are already fixed at first-attempt
    time, a retry just re-POSTs the exact same recorded intent."""
    now = now or datetime.now(timezone.utc)
    await conn.execute(
        webhook_deliveries.update()
        .where(
            webhook_deliveries.c.status == "DELIVERING",
            (webhook_deliveries.c.last_attempt_at.is_(None))
            | (webhook_deliveries.c.last_attempt_at < now - DELIVERY_LEASE_TIMEOUT),
        )
        .values(
            status="PENDING",
            next_retry_at=now,
            last_error={"message": "Recovered stale delivery lease"},
        )
    )
    candidate_ids = (
        select(webhook_deliveries.c.id)
        .where(
            webhook_deliveries.c.status == "PENDING",
            (webhook_deliveries.c.next_retry_at.is_(None))
            | (webhook_deliveries.c.next_retry_at <= now),
        )
        .order_by(webhook_deliveries.c.created_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    rows = (
        await conn.execute(
            webhook_deliveries.update()
            .where(webhook_deliveries.c.id.in_(candidate_ids))
            .values(status="DELIVERING", last_attempt_at=now)
            .returning(webhook_deliveries)
        )
    ).all()
    await conn.commit()

    retried = 0
    for row in rows:
        retried += 1
        body_bytes = (
            row.request_body.encode("utf-8")
            if row.request_body
            else json.dumps({"idempotency_key": row.idempotency_key, "retry": True}, sort_keys=True).encode("utf-8")
        )
        headers = {"Content-Type": "application/json"}
        if row.signature:
            headers["X-Procintel-Signature"] = f"sha256={row.signature}"
        try:
            destination = await pin_public_http_url(
                row.endpoint_url,
                allow_test_hosts=allow_test_hosts,
            )
            async with http_client.stream(
                "POST",
                destination.url,
                content=body_bytes,
                headers={**headers, **destination.headers},
                extensions=destination.extensions,
                follow_redirects=False,
            ) as response:
                succeeded = 200 <= response.status_code < 300
                status_code = response.status_code
        except (httpx.HTTPError, ValueError):
            succeeded = False
            status_code = None

        new_attempt_count = row.attempt_count + 1
        if succeeded:
            await conn.execute(
                webhook_deliveries.update()
                .where(
                    webhook_deliveries.c.id == row.id,
                    webhook_deliveries.c.status == "DELIVERING",
                )
                .values(
                    status="DELIVERED",
                    attempt_count=new_attempt_count,
                    last_attempt_at=now,
                    next_retry_at=None,
                    response_status=status_code,
                    last_error=None,
                )
            )
        elif new_attempt_count >= MAX_ATTEMPTS:
            await conn.execute(
                webhook_deliveries.update()
                .where(
                    webhook_deliveries.c.id == row.id,
                    webhook_deliveries.c.status == "DELIVERING",
                )
                .values(
                    status="FAILED",
                    attempt_count=new_attempt_count,
                    last_attempt_at=now,
                    next_retry_at=None,
                    response_status=status_code,
                    last_error={"message": "Delivery attempts exhausted"},
                )
            )
        else:
            await conn.execute(
                webhook_deliveries.update()
                .where(
                    webhook_deliveries.c.id == row.id,
                    webhook_deliveries.c.status == "DELIVERING",
                )
                .values(
                    status="PENDING",
                    attempt_count=new_attempt_count,
                    last_attempt_at=now,
                    next_retry_at=_next_retry_at(now, new_attempt_count),
                    response_status=status_code,
                    last_error={"message": "Delivery attempt failed"},
                )
            )
        await conn.commit()

    return retried
