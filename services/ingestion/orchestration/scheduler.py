"""Cursor/watermark-driven job scheduling — description.txt §35-36, Στάδιο 1.

No Celery/Redis/Prefect/Dagster here, even though §11's recommended stack
names them: every other MVP-scope decision this codebase has made so far
("Postgres is enough" for `/v1/search`, the analytics marts, alerts) picked
Postgres over new infra when Postgres could do the job, and a due-job scan
over `source_cursors`/`mart_refresh_state` plus `pg_advisory_lock` for
mutual exclusion covers exactly what's needed here: run each job at most
once per its interval, don't double-run if two schedulers overlap, resume
from the last successful watermark after a crash. This is a real,
production-operable pattern (driven by a cron entry, a systemd timer, or a
Kubernetes CronJob calling `cli.py run-once`), not a toy — adding a real
queue/broker is a legitimate future upgrade if concurrency needs outgrow a
single scheduler process, not a gap in this implementation.

A cursor only advances after the records of a day are in: `run_window` is
called one day at a time (`chunk_days`), and after each day that returned
without core record failures the cursor moves to that day. A raised
exception stops the job where it is: the days before it stay counted, the
failed day is tried again on the next pass. `last_success_at` is set only
when the whole window ran, so a run stopped half-way is due again at once.

When the failure comes from the source itself (a rate limit, a 5xx, an open
circuit, a dropped connection), the other jobs of the same source are left
for the next night as well: asking again straight away only meets the same
limit and costs hours of retry pauses.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

import httpx
import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.domain.tables import connector_runs, source_cursors
from packages.source_clients.pg_lock import advisory_unlock, try_advisory_lock
from packages.source_clients.retry import (
    CircuitOpenError,
    RateLimitedError,
    TransientServerError,
)

logger = logging.getLogger("procintel.scheduler")

RunWindow = Callable[[AsyncConnection, date, date], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class ScheduledJob:
    source_system: str
    resource_type: str
    partition_key: str
    window_days: int
    backfill_start_date: date
    min_interval: timedelta  # how long a successful run is considered "fresh" before due again
    run_window: RunWindow
    # Daily ingestion re-reads a short trailing window so late publications
    # and corrected source records are picked up without replaying history.
    # Historical backfills keep this at zero and continue to use the cursor.
    rolling_lookback_days: int = 0
    # Days handed to one `run_window` call. One day at a time means a limit
    # hit on day 4 keeps days 1-3, and the next pass starts at day 4.
    chunk_days: int = 1


@dataclass(frozen=True)
class JobRunOutcome:
    job: ScheduledJob
    ran: bool
    skipped_reason: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    error: str | None = None
    result: dict[str, Any] | None = None
    # The last day of the window the cursor now covers (None: none of it).
    kept_to: date | None = None
    # The first day of the call that raised, when the run stopped early.
    stopped_on: date | None = None
    # The failure came from the source (limit, outage), not from our side.
    upstream: bool = False


def _lock_key(job: ScheduledJob) -> str:
    return f"procintel:orchestration:{job.source_system}:{job.resource_type}:{job.partition_key}"


def compute_window(
    *,
    cursor_value: dict[str, Any] | None,
    last_success_at: datetime | None,
    job: ScheduledJob,
    now: datetime,
) -> tuple[date, date] | None:
    """Pure date-window logic, split out from `run_due_jobs` so it's unit
    testable without a database. Returns None if the job isn't due yet
    (still within `min_interval` of its last success) or is already caught
    up to today (date_from would be in the future)."""
    if job.window_days <= 0:
        raise ValueError("window_days must be positive")
    if job.chunk_days <= 0:
        raise ValueError("chunk_days must be positive")
    if job.rolling_lookback_days < 0:
        raise ValueError("rolling_lookback_days must be non-negative")

    if last_success_at is not None and now - last_success_at < job.min_interval:
        return None

    today = now.date()
    if job.rolling_lookback_days:
        rolling_date_from = max(
            job.backfill_start_date,
            today - timedelta(days=job.rolling_lookback_days - 1),
        )
        if cursor_value and cursor_value.get("last_ingested_date"):
            next_unseen_date = date.fromisoformat(
                str(cursor_value["last_ingested_date"])
            ) + timedelta(days=1)
            if next_unseen_date < rolling_date_from:
                date_from = max(job.backfill_start_date, next_unseen_date)
                date_to = min(
                    date_from + timedelta(days=job.window_days - 1),
                    today,
                )
                return date_from, date_to
        return rolling_date_from, today

    # Days are kept one by one, so a cursor can have moved even though no
    # window has finished yet: resume from it either way.
    if cursor_value and cursor_value.get("last_ingested_date"):
        date_from = date.fromisoformat(str(cursor_value["last_ingested_date"])) + timedelta(days=1)
    else:
        date_from = job.backfill_start_date

    if date_from > today:
        return None
    date_to = min(date_from + timedelta(days=job.window_days - 1), today)
    return date_from, date_to


_UPSTREAM_ERRORS = (
    RateLimitedError,
    TransientServerError,
    CircuitOpenError,
    httpx.TransportError,
)
# A run row still RUNNING after this long belongs to a program that stopped
# (a restart, a crash); nothing else finishes it.
INTERRUPTED_AFTER = timedelta(hours=12)


def is_upstream_error(exc: BaseException) -> bool:
    """True when the source refused or failed (429, 5xx, open circuit, lost
    connection), looking through wrapped exceptions too."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, _UPSTREAM_ERRORS):
            return True
        if isinstance(current, httpx.HTTPStatusError):
            status = current.response.status_code
            if status == 429 or status >= 500:
                return True
        current = current.__cause__ or current.__context__
    return False


def _error_message(exc: BaseException) -> str:
    text = str(exc).strip()
    return text if text else type(exc).__name__


def _merge_results(total: dict[str, Any], part: dict[str, Any]) -> None:
    """Adds one day's result into the window total: numbers are summed,
    per-provider counts are summed per key, failure lists keep the first 10."""
    for key, value in part.items():
        if isinstance(value, bool):
            total[key] = value
        elif isinstance(value, (int, float)):
            total[key] = total.get(key, 0) + value
        elif isinstance(value, dict):
            bucket = total.setdefault(key, {})
            if isinstance(bucket, dict):
                for inner_key, inner_value in value.items():
                    if isinstance(inner_value, (int, float)) and not isinstance(inner_value, bool):
                        bucket[inner_key] = bucket.get(inner_key, 0) + inner_value
                    else:
                        bucket[inner_key] = inner_value
        elif isinstance(value, list):
            items = total.setdefault(key, [])
            if isinstance(items, list):
                items.extend(value[: max(0, 10 - len(items))])
        else:
            total[key] = value


def _failure_counts(result: dict[str, Any]) -> tuple[int, int]:
    core = int(result.get("records_failed", 0))
    enrichment = int(result.get("enrichment_failed", 0)) + int(
        result.get("enrichment_callbacks_failed", 0)
    )
    return core, enrichment


def _failure_summary(result: dict[str, Any]) -> dict[str, Any] | None:
    core, enrichment = _failure_counts(result)
    if not core + enrichment:
        return None
    return {
        "message": f"{core + enrichment} record/enrichment operation(s) failed",
        "core_failures": core,
        "enrichment_failures": enrichment,
        "failures": (
            list(result.get("record_failures", []))
            + list(result.get("enrichment_failures", []))
        )[:10],
    }


def _run_label(job: ScheduledJob, date_from: date, date_to: date) -> str:
    span = f"{date_from.isoformat()}:{date_to.isoformat()}"
    return span if job.partition_key == "GLOBAL" else f"{job.partition_key}:{span}"


def _cursor_date(cursor_value: dict[str, Any] | None) -> date | None:
    if cursor_value and cursor_value.get("last_ingested_date"):
        return date.fromisoformat(str(cursor_value["last_ingested_date"]))
    return None


async def close_interrupted_runs(conn: AsyncConnection) -> int:
    """Marks scheduled runs left RUNNING by a stopped program as FAILED, so
    the run list and the health checks don't show them as still going."""
    result = await conn.execute(
        connector_runs.update()
        .where(
            connector_runs.c.status == "RUNNING",
            connector_runs.c.triggered_by == "SCHEDULE",
            connector_runs.c.started_at < sa.func.now() - INTERRUPTED_AFTER,
        )
        .values(
            status="FAILED",
            finished_at=sa.func.now(),
            error={"message": "interrupted: the program stopped before this run finished"},
        )
    )
    await conn.commit()
    return int(result.rowcount or 0)


@dataclass
class _JobState:
    cursor: date | None
    advancing: bool = True
    total: dict[str, Any] = field(default_factory=dict)


async def run_due_jobs(
    conn: AsyncConnection, jobs: list[ScheduledJob], *, now: datetime | None = None
) -> list[JobRunOutcome]:
    now = now or datetime.now(timezone.utc)
    outcomes: list[JobRunOutcome] = []
    # source_system -> the refusal that stopped it tonight
    refused: dict[str, str] = {}

    interrupted = await close_interrupted_runs(conn)
    if interrupted:
        logger.warning(
            "%s scheduled run(s) were left unfinished by a stopped program; marked FAILED",
            interrupted,
            extra={"event": "interrupted_runs_closed", "count": interrupted},
        )

    for job in jobs:
        if job.source_system in refused:
            outcomes.append(
                JobRunOutcome(
                    job=job,
                    ran=False,
                    skipped_reason=(
                        f"left for the next run: {job.source_system} refused earlier "
                        f"({refused[job.source_system]})"
                    ),
                )
            )
            continue
        outcome = await _run_job(conn, job, now)
        if outcome.upstream and outcome.error:
            refused[job.source_system] = outcome.error
        outcomes.append(outcome)

    return outcomes


async def _run_job(conn: AsyncConnection, job: ScheduledJob, now: datetime) -> JobRunOutcome:
    lock_key = _lock_key(job)
    if not await try_advisory_lock(conn, lock_key):
        return JobRunOutcome(job=job, ran=False, skipped_reason="locked by another scheduler")

    cursor_filter = (
        source_cursors.c.source_system == job.source_system,
        source_cursors.c.resource_type == job.resource_type,
        source_cursors.c.partition_key == job.partition_key,
    )
    try:
        cursor_row = (await conn.execute(select(source_cursors).where(*cursor_filter))).first()
        window = compute_window(
            cursor_value=cursor_row.cursor_value if cursor_row is not None else None,
            last_success_at=cursor_row.last_success_at if cursor_row is not None else None,
            job=job,
            now=now,
        )
        if window is None:
            return JobRunOutcome(job=job, ran=False, skipped_reason="not due")
        date_from, date_to = window

        if cursor_row is None:
            await conn.execute(
                source_cursors.insert().values(
                    source_system=job.source_system,
                    resource_type=job.resource_type,
                    partition_key=job.partition_key,
                    cursor_value={},
                    last_attempt_at=now,
                )
            )
        else:
            await conn.execute(
                source_cursors.update().where(*cursor_filter).values(last_attempt_at=now)
            )
        await conn.commit()

        state = _JobState(cursor=_cursor_date(cursor_row.cursor_value if cursor_row is not None else None))
        label = f"{job.source_system}/{job.resource_type}/{job.partition_key}"
        logger.info(
            "%s: started %s..%s",
            label,
            date_from,
            date_to,
            extra={"event": "step_started", "step": label},
        )

        day = date_from
        while day <= date_to:
            chunk_to = min(day + timedelta(days=job.chunk_days - 1), date_to)
            stopped = await _run_chunk(conn, job, state, day, chunk_to, cursor_filter)
            if stopped is not None:
                message, upstream = stopped
                kept_to = state.cursor if state.cursor is not None and state.cursor >= date_from else None
                logger.warning(
                    "%s: stopped on %s (%s); kept up to %s",
                    label,
                    day,
                    message,
                    kept_to,
                    extra={
                        "event": "window_stopped",
                        "step": label,
                        "stopped_on": day.isoformat(),
                        "kept_to": kept_to.isoformat() if kept_to else None,
                        "upstream": upstream,
                    },
                )
                return JobRunOutcome(
                    job=job,
                    ran=False,
                    date_from=date_from,
                    date_to=date_to,
                    error=message,
                    result=state.total or None,
                    kept_to=kept_to,
                    stopped_on=day,
                    upstream=upstream,
                )
            day = chunk_to + timedelta(days=1)

        finished: dict[str, Any] = {"last_error": _failure_summary(state.total)}
        if state.advancing:
            finished["last_success_at"] = now
        await conn.execute(source_cursors.update().where(*cursor_filter).values(**finished))
        await conn.commit()
        kept_to = state.cursor if state.cursor is not None and state.cursor >= date_from else None
        return JobRunOutcome(
            job=job,
            ran=True,
            date_from=date_from,
            date_to=date_to,
            result=state.total,
            kept_to=kept_to,
        )
    finally:
        await advisory_unlock(conn, lock_key)
        await conn.commit()


async def _run_chunk(
    conn: AsyncConnection,
    job: ScheduledJob,
    state: _JobState,
    date_from: date,
    date_to: date,
    cursor_filter: tuple,
) -> tuple[str, bool] | None:
    """Runs one call of `run_window` and records it. Returns (message,
    upstream) when the call raised, None when it returned."""
    run_id = uuid.uuid4()
    await conn.execute(
        connector_runs.insert().values(
            id=run_id,
            source_system=job.source_system,
            resource_type=job.resource_type,
            partition_key=_run_label(job, date_from, date_to),
            run_type="INCREMENTAL",
            status="RUNNING",
            triggered_by="SCHEDULE",
        )
    )
    await conn.commit()

    try:
        result = await job.run_window(conn, date_from, date_to)
    except Exception as exc:  # noqa: BLE001 — deliberately broad: any failure must not advance the watermark
        # Connector SQL failures abort the active PostgreSQL
        # transaction. Recover it before persisting run state.
        await conn.rollback()
        message = _error_message(exc)
        upstream = is_upstream_error(exc)
        await conn.execute(
            source_cursors.update()
            .where(*cursor_filter)
            .values(
                last_error={
                    "message": message,
                    "stopped_on": date_from.isoformat(),
                    "upstream": upstream,
                }
            )
        )
        await conn.execute(
            connector_runs.update()
            .where(connector_runs.c.id == run_id)
            .values(
                status="FAILED",
                finished_at=datetime.now(timezone.utc),
                error={"message": message, "upstream": upstream},
            )
        )
        await conn.commit()
        return message, upstream

    core_failures, enrichment_failures = _failure_counts(result)
    run_error = _failure_summary(result)
    if core_failures:
        # A day with records that didn't go in holds the cursor before it;
        # the later days still run so their data is in, and are read
        # again (harmlessly) until the failed day goes through.
        state.advancing = False
    cursor_update: dict[str, Any] = {}
    if state.advancing and (state.cursor is None or date_to > state.cursor):
        state.cursor = date_to
        cursor_update["cursor_value"] = {"last_ingested_date": date_to.isoformat()}
    if cursor_update:
        await conn.execute(source_cursors.update().where(*cursor_filter).values(**cursor_update))
    await conn.execute(
        connector_runs.update()
        .where(connector_runs.c.id == run_id)
        .values(
            status="PARTIAL" if run_error else "SUCCEEDED",
            finished_at=datetime.now(timezone.utc),
            records_fetched=result.get("records_fetched", 0),
            records_upserted=result.get("records_upserted", 0),
            records_unchanged=result.get("records_unchanged", 0),
            records_failed=core_failures,
            enrichment_succeeded=sum(
                int(value) for value in result.get("enrichment_succeeded", {}).values()
            ),
            enrichment_failed=enrichment_failures,
            enrichment_deferred=sum(
                int(value) for value in result.get("enrichment_deferred", {}).values()
            ),
            pages_fetched=result.get("pages_fetched", 0),
            metrics={
                key: value
                for key, value in result.items()
                if key not in {"record_failures", "enrichment_failures"}
            },
            error=run_error,
        )
    )
    await conn.commit()
    _merge_results(state.total, result)
    return None
