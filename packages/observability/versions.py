"""Which code each long-running service runs, so a partial deploy is noticed.

On 30 Dec 2026 the PC's containers ran three code versions: the nightly
collector that stores the verdicts ran 20 Dec code, the worker 21 Dec code and
the API newer code, so the tender list and the tender page used different odds.

- Images are built with ``PROCINTEL_COMMIT`` (``infra/server/deploy.sh``).
- ``/health`` of the API and the web shows it.
- The Python services write theirs to ``service_versions`` when they start
  (migration 84), since the worker and the scheduler answer no HTTP.
- The maintenance service compares them every cycle and alerts the operator
  when they disagree (``services.alerts.ops_alerts.VersionWatch``).

A row is the commit of the service's last start. A service that is removed
for good leaves its row behind: delete it by hand.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

logger = logging.getLogger("procintel.versions")

SERVICES = ("api", "web", "job-worker", "ingestion-scheduler", "platform-maintenance")
UNKNOWN = "unknown"
_COMMIT = re.compile(r"[0-9a-f]{7,40}")
_STARTED_AT = datetime.now(timezone.utc)


def current_commit() -> str:
    """The commit this image was built from, or "unknown" (built without it)."""
    value = os.environ.get("PROCINTEL_COMMIT", "").strip().lower()
    return value if _COMMIT.fullmatch(value) else UNKNOWN


def clean_commit(value: object) -> str | None:
    """A commit another service reported, or None when it says nothing usable."""
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    return value if value == UNKNOWN or _COMMIT.fullmatch(value) else None


async def record_version(conn: AsyncConnection, service: str) -> None:
    """Write this process's commit for ``service``. Commits."""
    await conn.execute(
        sa.text(
            """
            INSERT INTO service_versions (service, commit, started_at, recorded_at)
            VALUES (:service, :commit, :started_at, now())
            ON CONFLICT (service) DO UPDATE
               SET commit = EXCLUDED.commit, started_at = EXCLUDED.started_at, recorded_at = now()
            """
        ),
        {"service": service, "commit": current_commit(), "started_at": _STARTED_AT},
    )
    await conn.commit()


class VersionRecorder:
    """Records the version once, retrying on later cycles while the database
    (or, before migration 84, the table) is not there. Never raises."""

    def __init__(self, service: str) -> None:
        self.service = service
        self.recorded = False
        self._warned = False

    async def ensure(self, conn: AsyncConnection) -> bool:
        if self.recorded:
            return True
        try:
            await record_version(conn, self.service)
        except Exception as exc:  # noqa: BLE001 - a version note must never stop a service
            try:
                await conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            logger.log(
                logging.DEBUG if self._warned else logging.WARNING,
                "%s: could not record the running version (%s); trying again next cycle",
                self.service, type(exc).__name__,
                extra={"event": "version_not_recorded", "service_name": self.service},
            )
            self._warned = True
            return False
        self.recorded = True
        logger.info(
            "%s runs commit %s", self.service, current_commit(),
            extra={"event": "version_recorded", "service_name": self.service, "commit": current_commit()},
        )
        return True


async def note_version(engine: AsyncEngine, recorder: VersionRecorder) -> bool:
    """``recorder.ensure`` on a connection of its own. Never raises."""
    if recorder.recorded:
        return True
    try:
        async with engine.connect() as conn:
            return await recorder.ensure(conn)
    except Exception:  # noqa: BLE001 - the database may be down; next cycle tries again
        return False


async def recorded_versions(conn: AsyncConnection) -> dict[str, str]:
    rows = (await conn.execute(sa.text("SELECT service, commit FROM service_versions"))).all()
    return {row.service: row.commit for row in rows}


def mismatch(versions: Mapping[str, str | None], expected: tuple[str, ...] = SERVICES) -> str | None:
    """None when every expected service that reported runs the same commit,
    otherwise who runs what, e.g. "api, web: 50e5fb6; job-worker: 57e1462".

    A service that reported nothing (stopped, unreachable, or never started
    with this code) is not compared, but is named when there is a mismatch.
    "unknown" (an image built without the commit) counts as a version of its
    own: it is how a hand-built image shows up beside a deployed one."""
    by_commit: dict[str, list[str]] = {}
    silent = []
    for service in expected:
        commit = clean_commit(versions.get(service))
        if commit is None:
            silent.append(service)
        else:
            by_commit.setdefault(commit, []).append(service)
    if len(by_commit) <= 1:
        return None
    # The commit most services run first, then the odd ones out.
    groups = sorted(by_commit.items(), key=lambda item: (-len(item[1]), item[0]))
    text = "; ".join(f"{', '.join(services)}: {commit}" for commit, services in groups)
    if silent:
        text += f"; not reported: {', '.join(silent)}"
    return text
