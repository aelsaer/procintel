"""SMTP email delivery — description.txt §5.8/§32's EMAIL channel.

Uses the standard-library `smtplib`, not a new dependency, wrapped in
`asyncio.to_thread` the same way `services/documents/ocr.py` wraps the
blocking `subprocess.run` call — consistent pattern for "this one
operation is synchronous, everything around it isn't."
"""

from __future__ import annotations

import asyncio
import os
import re
import smtplib
import ssl
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.domain.tables import alert_delivery_targets, email_deliveries

from .formatting import format_alert

MAX_EMAIL_ATTEMPTS = 8
_EMAIL_PATTERN = re.compile(r"[^@\s<>(),;:\"\[\]]+@[^@\s<>(),;:\"\[\]]+\.[^@\s<>(),;:\"\[\]]+")


def is_valid_email_address(value: str) -> bool:
    return len(value) <= 254 and _EMAIL_PATTERN.fullmatch(value.strip()) is not None and value == value.strip()


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int = 587
    username: str | None = None
    password: str | None = None
    from_address: str = "alerts@procintel.example"
    use_tls: bool = True

    @classmethod
    def from_env(cls) -> "SmtpConfig":
        host = os.environ.get("SMTP_HOST")
        if not host:
            raise RuntimeError("SMTP_HOST is not set — required for EMAIL alert delivery")
        return cls(
            host=host,
            port=int(os.environ.get("SMTP_PORT", "587")),
            username=os.environ.get("SMTP_USERNAME"),
            password=os.environ.get("SMTP_PASSWORD"),
            from_address=os.environ.get("SMTP_FROM_ADDRESS", "alerts@procintel.example"),
            use_tls=os.environ.get("SMTP_USE_TLS", "true").lower() != "false",
        )


def _format_email(*, event_type: str, payload: dict[str, Any]) -> tuple[str, str]:
    message = format_alert(event_type=event_type, payload=payload)
    return message.subject, message.as_text()


def _send_sync(config: SmtpConfig, *, to_address: str, subject: str, body: str) -> None:
    message = EmailMessage()
    message["From"] = config.from_address
    message["To"] = to_address
    message["Subject"] = subject
    message.set_content(body)

    with smtplib.SMTP(config.host, config.port, timeout=10) as smtp:
        if config.use_tls:
            smtp.starttls(context=ssl.create_default_context())
        if config.username and config.password:
            smtp.login(config.username, config.password)
        smtp.send_message(message)


class EmailDeliveryError(RuntimeError):
    """At least one recipient hit a temporary failure and should be retried."""


def _is_permanent_rejection(exc: Exception) -> bool:
    # Only a 5xx answer to RCPT TO says the address itself is bad. Sender,
    # authentication and connection failures are configuration or transient
    # problems and must not mark the recipient as rejected.
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        codes = [code for code, _ in exc.recipients.values()]
        return bool(codes) and all(int(code) >= 500 for code in codes)
    return False


class EmailDeliveryChannel:
    """Sends one email per active EMAIL `alert_delivery_targets` row for the
    firing rule, recording a receipt per recipient in `email_deliveries`.

    A retry of the same event (a digest run that failed earlier) only emails
    recipients without a SENT receipt. A permanent rejection is recorded as
    REJECTED and not retried. Temporary failures are attempted for every
    recipient first and then raised together, so one bad address can neither
    block nor duplicate mail for the others. A missing SMTP configuration still
    raises before anything is sent."""

    def __init__(self, config: SmtpConfig | None = None, *, max_attempts: int = MAX_EMAIL_ATTEMPTS) -> None:
        self._config = config
        self._max_attempts = max_attempts

    def _resolve_config(self) -> SmtpConfig:
        return self._config or SmtpConfig.from_env()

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
                    alert_delivery_targets.c.channel_type == "EMAIL",
                    alert_delivery_targets.c.is_active.is_(True),
                )
            )
        ).all()
        if not targets:
            return

        config = self._resolve_config()
        subject, body = _format_email(event_type=event_type, payload=payload)
        temporary_failures: list[str] = []
        for target in targets:
            idempotency_key = f"{event_type}:{alert_event_id}:{target.id}"
            await conn.execute(
                pg_insert(email_deliveries)
                .values(
                    id=uuid.uuid4(),
                    tenant_id=tenant_id,
                    alert_event_id=alert_event_id,
                    target_id=target.id,
                    recipient=target.target,
                    idempotency_key=idempotency_key,
                )
                .on_conflict_do_nothing(index_elements=["tenant_id", "idempotency_key"])
            )
            receipt = (
                await conn.execute(
                    select(email_deliveries)
                    .where(
                        email_deliveries.c.tenant_id == tenant_id,
                        email_deliveries.c.idempotency_key == idempotency_key,
                    )
                    .with_for_update()
                )
            ).one()
            if receipt.status in {"SENT", "REJECTED", "FAILED"}:
                await conn.commit()
                continue

            now = datetime.now(timezone.utc)
            attempts = receipt.attempt_count + 1
            values: dict[str, Any] = {"attempt_count": attempts, "last_attempt_at": now}
            if not is_valid_email_address(target.target):
                values.update(status="REJECTED", last_error="Invalid email address")
            else:
                try:
                    await asyncio.to_thread(
                        _send_sync, config, to_address=target.target, subject=subject, body=body
                    )
                except (smtplib.SMTPException, OSError) as exc:
                    if _is_permanent_rejection(exc):
                        values.update(status="REJECTED", last_error=f"Rejected by the mail server: {exc}"[:500])
                    else:
                        exhausted = attempts >= self._max_attempts
                        values.update(
                            status="FAILED" if exhausted else "PENDING",
                            last_error=f"{type(exc).__name__}: {exc}"[:500],
                        )
                        if not exhausted:
                            temporary_failures.append(target.target)
                else:
                    values.update(status="SENT", sent_at=now, last_error=None)
            await conn.execute(
                email_deliveries.update().where(email_deliveries.c.id == receipt.id).values(**values)
            )
            # Persist each receipt at once: a later failure rolls back the
            # caller's transaction, and that must not erase "already sent".
            await conn.commit()

        if temporary_failures:
            raise EmailDeliveryError(
                f"email delivery failed temporarily for {len(temporary_failures)} recipient(s)"
            )
