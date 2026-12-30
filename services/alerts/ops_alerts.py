"""Alerts for whoever runs ProcIntel: a failed nightly step, a database
that stays unreachable, and the all-clear when it comes back.

Every alert is written to the log at ERROR (``event=ops_alert``), so it
appears in ``docker logs`` whatever else is configured. When
``PROCINTEL_OPS_ALERT_EMAIL`` is set, the alert is also e-mailed through the
same SMTP settings as the e-mail alert channel (``SMTP_HOST`` and the rest).
The same alert key is e-mailed at most once per cooldown
(``PROCINTEL_OPS_ALERT_COOLDOWN_SECONDS``, default 6 hours), so a database
outage sends one message, not one every few minutes. Recovery messages use
their own key.

Sending never raises: an alert that can't be e-mailed is logged as such.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass
from typing import Callable, Mapping

from packages.observability.logs import redact
from packages.observability.versions import mismatch

from .email_delivery import SmtpConfig, _send_sync, is_valid_email_address

logger = logging.getLogger("procintel.ops_alerts")

DEFAULT_COOLDOWN_SECONDS = 6 * 3600


@dataclass(frozen=True)
class OpsAlertResult:
    logged: bool
    emailed: bool
    reason: str | None = None


class OpsAlerter:
    def __init__(
        self,
        *,
        recipients: list[str] | None = None,
        smtp_config: SmtpConfig | None = None,
        cooldown_seconds: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._recipients = recipients
        self._smtp_config = smtp_config
        self._cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._last_emailed: dict[str, float] = {}

    def _resolved_recipients(self) -> list[str]:
        if self._recipients is not None:
            return self._recipients
        raw = os.environ.get("PROCINTEL_OPS_ALERT_EMAIL", "")
        return [value.strip() for value in raw.split(",") if value.strip()]

    def _cooldown(self) -> float:
        if self._cooldown_seconds is not None:
            return self._cooldown_seconds
        try:
            return float(os.environ.get("PROCINTEL_OPS_ALERT_COOLDOWN_SECONDS", DEFAULT_COOLDOWN_SECONDS))
        except ValueError:
            return DEFAULT_COOLDOWN_SECONDS

    def forget(self, key: str) -> None:
        """Let the next alert with this key be e-mailed at once."""
        self._last_emailed.pop(key, None)

    def send(self, subject: str, body: str, *, key: str, level: int = logging.ERROR) -> OpsAlertResult:
        subject = redact(subject)
        body = redact(body)
        logger.log(
            level,
            "%s",
            subject,
            extra={"event": "ops_alert", "alert_key": key, "details": body},
        )
        recipients = self._resolved_recipients()
        if not recipients:
            return OpsAlertResult(logged=True, emailed=False, reason="PROCINTEL_OPS_ALERT_EMAIL is not set")
        invalid = [value for value in recipients if not is_valid_email_address(value)]
        if invalid:
            logger.warning(
                "operator alert not e-mailed: PROCINTEL_OPS_ALERT_EMAIL has %d invalid address(es)",
                len(invalid),
                extra={"event": "ops_alert_not_emailed", "alert_key": key},
            )
            return OpsAlertResult(logged=True, emailed=False, reason="invalid recipient address")
        now = self._clock()
        last = self._last_emailed.get(key)
        if last is not None and now - last < self._cooldown():
            logger.info(
                "operator alert %s already e-mailed %.0f minutes ago; not sent again",
                key,
                (now - last) / 60,
                extra={"event": "ops_alert_suppressed", "alert_key": key},
            )
            return OpsAlertResult(logged=True, emailed=False, reason="cooldown")
        try:
            config = self._smtp_config or SmtpConfig.from_env()
        except RuntimeError as exc:
            logger.warning(
                "operator alert not e-mailed: %s",
                exc,
                extra={"event": "ops_alert_not_emailed", "alert_key": key},
            )
            return OpsAlertResult(logged=True, emailed=False, reason=str(exc))
        try:
            for recipient in recipients:
                _send_sync(config, to_address=recipient, subject=subject, body=body)
        except Exception as exc:  # noqa: BLE001 - an alert must never take its caller down
            logger.exception(
                "operator alert could not be e-mailed (%s)",
                type(exc).__name__,
                extra={"event": "ops_alert_not_emailed", "alert_key": key},
            )
            return OpsAlertResult(logged=True, emailed=False, reason=type(exc).__name__)
        self._last_emailed[key] = now
        logger.info(
            "operator alert e-mailed to %d recipient(s)",
            len(recipients),
            extra={"event": "ops_alert_emailed", "alert_key": key},
        )
        return OpsAlertResult(logged=True, emailed=True)

    async def send_async(
        self, subject: str, body: str, *, key: str, level: int = logging.ERROR
    ) -> OpsAlertResult:
        # smtplib blocks; keep it off the event loop like the alert channel does.
        return await asyncio.to_thread(self.send, subject, body, key=key, level=level)


_default: OpsAlerter | None = None


def default_alerter() -> OpsAlerter:
    """One alerter per process, so the cooldown spans every caller."""
    global _default
    if _default is None:
        _default = OpsAlerter()
    return _default


class DatabaseWatch:
    """Counts consecutive cycles that could not reach the database. After
    ``threshold`` of them it sends one alert; the first good cycle after an
    alert sends the all-clear."""

    def __init__(
        self,
        *,
        service: str,
        threshold: int = 3,
        alerter: OpsAlerter | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.service = service
        self.threshold = max(1, threshold)
        self._alerter = alerter
        self._clock = clock
        self.consecutive_failures = 0
        self.alerted = False
        self._first_failure_at: float | None = None

    @property
    def alerter(self) -> OpsAlerter:
        return self._alerter or default_alerter()

    async def failed(self, exc: BaseException) -> OpsAlertResult | None:
        self.consecutive_failures += 1
        if self._first_failure_at is None:
            self._first_failure_at = self._clock()
        if self.alerted or self.consecutive_failures < self.threshold:
            return None
        self.alerted = True
        minutes = (self._clock() - self._first_failure_at) / 60
        self.alerter.forget(f"database-recovered:{self.service}")
        return await self.alerter.send_async(
            f"ProcIntel: the database is unreachable ({self.service})",
            (
                f"The {self.service} service has not reached the database for "
                f"{self.consecutive_failures} cycles in a row (about {minutes:.0f} minutes).\n"
                f"Last error: {type(exc).__name__}: {exc}\n\n"
                "After a Docker Desktop restart, docker-postgres-1 usually needs a manual start.\n"
                "Check: docker ps -a --filter name=docker-postgres-1"
            ),
            key=f"database-unreachable:{self.service}",
        )

    async def ok(self) -> OpsAlertResult | None:
        result = None
        if self.alerted:
            started = self._first_failure_at if self._first_failure_at is not None else self._clock()
            minutes = (self._clock() - started) / 60
            result = await self.alerter.send_async(
                f"ProcIntel: the database is reachable again ({self.service})",
                f"The {self.service} service reached the database again after about {minutes:.0f} minutes.",
                key=f"database-recovered:{self.service}",
                level=logging.INFO,
            )
            # A new outage after this one must be reported, cooldown or not.
            self.alerter.forget(f"database-unreachable:{self.service}")
        elif self.consecutive_failures:
            logger.info(
                "database reachable again after %d failed cycle(s)",
                self.consecutive_failures,
                extra={"event": "database_ready", "service_name": self.service},
            )
        self.consecutive_failures = 0
        self.alerted = False
        self._first_failure_at = None
        return result


class VersionWatch:
    """Alerts when the services run different code (plan item 0.4).

    A deploy restarts the services one after another, so for a minute they
    disagree. The alert goes out only when the same disagreement is seen
    ``threshold`` checks in a row (the maintenance service checks every five
    minutes), again if it changes, and an all-clear once they agree."""

    def __init__(self, *, threshold: int = 2, alerter: OpsAlerter | None = None) -> None:
        self.threshold = max(1, threshold)
        self._alerter = alerter
        self.seen: str | None = None
        self.times_seen = 0
        self.alerted: str | None = None

    @property
    def alerter(self) -> OpsAlerter:
        return self._alerter or default_alerter()

    async def check(self, versions: Mapping[str, str | None]) -> OpsAlertResult | None:
        problem = mismatch(versions)
        if problem is None:
            self.seen, self.times_seen = None, 0
            if self.alerted is None:
                return None
            self.alerted = None
            self.alerter.forget("versions-differ")
            return await self.alerter.send_async(
                "ProcIntel: every service runs the same code again",
                "All services that report a version now run the same commit.",
                key="versions-agree",
                level=logging.INFO,
            )
        self.times_seen = self.times_seen + 1 if problem == self.seen else 1
        self.seen = problem
        if self.times_seen < self.threshold or problem == self.alerted:
            return None
        if self.alerted is not None:
            self.alerter.forget("versions-differ")
        self.alerted = problem
        self.alerter.forget("versions-agree")
        return await self.alerter.send_async(
            "ProcIntel: the services run different code",
            (
                f"Who runs what: {problem}.\n\n"
                "The tender list and the tender pages may then use different rules or odds.\n"
                "Deploy every service from one commit: infra/server/deploy.sh\n"
                "Check: curl -s http://127.0.0.1:8000/health; docker ps"
            ),
            key="versions-differ",
        )
