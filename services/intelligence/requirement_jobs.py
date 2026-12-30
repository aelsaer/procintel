"""Reading a tender's participation terms in the background ("Can I bid?").

A reading is asked for when someone opens a tender (OPENED). When it has
nothing else to do, the job worker also reads ahead the open tenders that got
Go or Consider (RECOMMENDED), only in workspaces whose company is known by
its ΑΦΜ and within a daily limit per workspace, so the cost stays known:
about $0.03 a tender with gpt-5.4-mini.

Readings are kept per workspace under row-level security, so the worker
looks at one workspace at a time, as the scoring worker does.

Each reading downloads the tender's ΚΗΜΔΗΣ notice if it is not there yet,
asks the model (`requirement_reader`), and stores the answer per workspace,
because the comparison depends on the company. A reading is done again only
when the tender's documents change, or after a failure when someone opens the
tender again, or once for a tender in lots read before the reader listed lots
(`read_before_lots`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from packages.observability.logs import RepeatedFailure
from packages.source_clients.rate_limit import TokenBucket
from packages.tenancy import all_tenant_ids, tenant_session
from services.ingestion.connectors.khmdhs.documents import process_khmdhs_attachment

from services.product.lots import lot_key
from services.product.proof import normalized

from .llm import LlmConfig
from .requirement_reader import ReadResult, read_requirements

PENDING = ("QUEUED", "RUNNING")
# A reading still RUNNING after this was cut off (a restart); it is taken again.
STALE_AFTER = timedelta(minutes=15)
MAX_ATTEMPTS = 3
# A tender without documents is looked at again after this, in case they appear.
RETRY_NO_DOCUMENTS_AFTER = timedelta(hours=12)
# ΚΗΜΔΗΣ notices downloaded for one tender, at most.
MAX_NOTICES = 4
DOWNLOADS_PER_MINUTE = 20
# Read-ahead readings a day per workspace (about $1.20 a day).
DEFAULT_RECOMMENDED_PER_DAY = 40
# A tender read ahead must leave at least this long to prepare an offer.
RECOMMEND_MIN_DAYS_LEFT = 3
RECOMMEND_EVERY = timedelta(minutes=10)
ERROR_CHARS = 400
_ATHENS = ZoneInfo("Europe/Athens")


def recommended_per_day() -> int:
    try:
        return max(0, int(os.getenv("PROCINTEL_REQUIREMENT_READINGS_PER_DAY", DEFAULT_RECOMMENDED_PER_DAY)))
    except ValueError:
        return DEFAULT_RECOMMENDED_PER_DAY


# --- what there is to read ---------------------------------------------------

_NOTICES = sa.text(
    """
    SELECT DISTINCT ON (adam.value_normalized) a.id AS act_id, a.title, source.resource_type,
           adam.value_normalized AS adam
    FROM procurement_acts a
    JOIN source_records source ON source.id = a.source_record_id AND source.source_system = 'KHMDHS'
    JOIN act_identifiers adam ON adam.act_id = a.id AND adam.scheme = 'ADAM'
    WHERE a.process_id = CAST(:process_id AS UUID) AND a.is_current AND a.act_type = 'NOTICE'
      AND source.resource_type = 'notice'
    ORDER BY adam.value_normalized, a.publication_date DESC NULLS LAST
    """
)

_TITLE = sa.text("SELECT title FROM procurement_processes WHERE id = CAST(:process_id AS UUID)")

_OWN_IDS = sa.text(
    """
    SELECT ARRAY(
        SELECT DISTINCT identifier.entity_id::TEXT FROM entity_identifiers identifier
        WHERE identifier.scheme = 'AFM' AND identifier.value_normalized = profile.company_afm
          AND identifier.is_current
    ) AS own_ids
    FROM business_profiles profile
    WHERE profile.tenant_id = CAST(:tenant_id AS UUID)
    """
)

_CERTIFICATES = sa.text(
    """
    SELECT title, certificate_type, expires_at FROM tenant_certificates
    WHERE tenant_id = CAST(:tenant_id AS UUID)
    ORDER BY title
    """
)


async def notices(conn: AsyncConnection, process_id: uuid.UUID) -> list[Any]:
    return list((await conn.execute(_NOTICES, {"process_id": str(process_id)})).all())


async def download_notices(
    conn: AsyncConnection, process_id: uuid.UUID, *, limiter: TokenBucket | None = None,
) -> list[str]:
    """Download the tender's ΚΗΜΔΗΣ notices that are not there yet. Returns the
    errors; one bad file does not stop the others."""
    errors: list[str] = []
    for row in (await notices(conn, process_id))[:MAX_NOTICES]:
        try:
            if limiter is not None:
                await limiter.acquire()
            await process_khmdhs_attachment(
                conn, resource=row.resource_type, adam=row.adam, act_id=row.act_id, title=row.title,
            )
            await conn.commit()
        except Exception as exc:  # noqa: BLE001 - keep the other notices
            await conn.rollback()
            errors.append(f"{row.adam}: {type(exc).__name__}: {exc}"[:ERROR_CHARS])
    return errors


# The same pages `load_pages` reads, counted per document (see `documents_key`).
_PAGE_COUNTS = sa.text(
    """
    SELECT page.document_id::TEXT AS document_id, count(DISTINCT page.page_number) AS pages
    FROM procurement_acts a
    JOIN document_act_links link ON link.act_id = a.id
    JOIN document_pages page ON page.document_id = link.document_id
    WHERE a.process_id = CAST(:process_id AS UUID) AND a.is_current AND length(page.text) > 20
    GROUP BY 1
    """
)


async def current_documents_key(conn: AsyncConnection, process_id: uuid.UUID) -> str:
    rows = (await conn.execute(_PAGE_COUNTS, {"process_id": str(process_id)})).all()
    # Sorted here, not by the database's collation, to match `documents_key`.
    return ",".join(f"{document}:{pages}" for document, pages in sorted((row.document_id, row.pages) for row in rows))


# --- asking for a reading ----------------------------------------------------

_READING = sa.text(
    """
    SELECT tenant_id, process_id, status, reason, requested_at, started_at, finished_at, attempts,
           documents_key, pages_total, pages_read, model, input_tokens, output_tokens, result, error
    FROM tender_requirement_readings
    WHERE tenant_id = CAST(:tenant_id AS UUID) AND process_id = CAST(:process_id AS UUID)
    """
)

_QUEUE = sa.text(
    """
    INSERT INTO tender_requirement_readings (tenant_id, process_id, status, reason, requested_at, attempts, error)
    VALUES (CAST(:tenant_id AS UUID), CAST(:process_id AS UUID), 'QUEUED', :reason, :now, 0, NULL)
    ON CONFLICT (tenant_id, process_id) DO UPDATE
    SET status = 'QUEUED', requested_at = EXCLUDED.requested_at, attempts = 0, error = NULL,
        reason = CASE WHEN tender_requirement_readings.reason = 'OPENED' THEN 'OPENED' ELSE EXCLUDED.reason END
    """
)


async def load_reading(conn: AsyncConnection, *, tenant_id: uuid.UUID, process_id: uuid.UUID) -> dict[str, Any] | None:
    row = (await conn.execute(_READING, {"tenant_id": str(tenant_id), "process_id": str(process_id)})).mappings().first()
    return dict(row) if row else None


async def needs_reading(
    conn: AsyncConnection, reading: dict[str, Any] | None, *, process_id: uuid.UUID, now: datetime,
) -> bool:
    """Whether to (re)queue: never read, failed, cut off, or the documents changed."""
    if reading is None:
        return True
    status = reading["status"]
    if status == "QUEUED":
        return False
    if status == "RUNNING":
        return reading["started_at"] is None or reading["started_at"] < now - STALE_AFTER
    if status in {"FAILED", "NO_MODEL"}:
        return True
    current = await current_documents_key(conn, process_id)
    if status == "NO_DOCUMENTS":
        stale = reading["finished_at"] is None or reading["finished_at"] < now - RETRY_NO_DOCUMENTS_AFTER
        return bool(current) or stale
    return bool(current) and (current != reading["documents_key"] or read_before_lots(reading))


# "3 τμήματα", "9 ομάδες/παρτίδες", "Μέγιστος αριθμός παρτίδων"; or two
# different lots named ("Τμήμα 1 και Τμήμα 2", "ΤΜΗΜΑ Α, ΤΜΗΜΑ Β").
_SEVERAL_LOTS = re.compile(r"(?<![\d.,])(?:[2-9]|[1-9]\d)\s+(?:ΤΜΗΜΑΤΑ|ΟΜΑΔΕΣ|ΠΑΡΤΙΔΕΣ|LOTS)\b|"
                           r"ΑΡΙΘΜ\w*\s+(?:ΤΜΗΜΑΤΩΝ|ΟΜΑΔΩΝ|ΠΑΡΤΙΔΩΝ)")
_LOT_NAMED = re.compile(r"(?:ΤΜΗΜΑ|ΟΜΑΔΑ|ΠΑΡΤΙΔΑ|LOT)[\s-]*(\d+|[Α-ΩA-Z])\b")


def read_before_lots(reading: dict[str, Any]) -> bool:
    """A reading from before the reader listed the lots, of a tender its own
    summary says has several: read once more, for the lot combinations."""
    result = reading.get("result") or {}
    if reading.get("status") != "READ" or not isinstance(result, dict) or "lot_list" in result:
        return False
    text = normalized(str(result.get("lots") or ""))
    if _SEVERAL_LOTS.search(text):
        return True
    return len({lot_key(match.group(1)) for match in _LOT_NAMED.finditer(text)}) >= 2


async def request_reading(
    conn: AsyncConnection, *, tenant_id: uuid.UUID, process_id: uuid.UUID, reason: str = "OPENED",
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Queue a reading if one is needed and return the reading. The caller commits."""
    now = now or datetime.now(timezone.utc)
    reading = await load_reading(conn, tenant_id=tenant_id, process_id=process_id)
    if await needs_reading(conn, reading, process_id=process_id, now=now):
        await conn.execute(
            _QUEUE, {"tenant_id": str(tenant_id), "process_id": str(process_id), "reason": reason, "now": now},
        )
        reading = await load_reading(conn, tenant_id=tenant_id, process_id=process_id)
    return reading


# --- doing a reading ---------------------------------------------------------

_GIVE_UP = sa.text(
    """
    UPDATE tender_requirement_readings
    SET status = 'FAILED', finished_at = clock_timestamp(), error = 'Διακόπηκε τρεις φορές.'
    WHERE tenant_id = CAST(:tenant_id AS UUID) AND status = 'RUNNING'
      AND started_at < now() - CAST(:stale AS INTERVAL) AND attempts >= :max_attempts
    """
)

_CLAIM = sa.text(
    """
    UPDATE tender_requirement_readings reading
    SET status = 'RUNNING', started_at = now(), attempts = reading.attempts + 1
    FROM (
        SELECT tenant_id, process_id FROM tender_requirement_readings
        WHERE tenant_id = CAST(:tenant_id AS UUID)
          AND (status = 'QUEUED'
               OR (status = 'RUNNING' AND started_at < now() - CAST(:stale AS INTERVAL) AND attempts < :max_attempts))
          AND (reason = 'OPENED' OR NOT :opened_only)
        ORDER BY (reason = 'OPENED') DESC, requested_at
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    ) next_one
    WHERE reading.tenant_id = next_one.tenant_id AND reading.process_id = next_one.process_id
    RETURNING reading.tenant_id, reading.process_id, reading.reason
    """
)

# clock_timestamp(): the transaction began before the model was asked.
_STORE = sa.text(
    """
    UPDATE tender_requirement_readings
    SET status = :status, finished_at = clock_timestamp(), documents_key = :documents_key, pages_total = :pages_total,
        pages_read = :pages_read, model = :model, input_tokens = :input_tokens, output_tokens = :output_tokens,
        result = CAST(:result AS JSONB), error = :error
    WHERE tenant_id = CAST(:tenant_id AS UUID) AND process_id = CAST(:process_id AS UUID) AND status = 'RUNNING'
    """
)

_FAIL = sa.text(
    """
    UPDATE tender_requirement_readings SET status = 'FAILED', finished_at = clock_timestamp(), error = :error
    WHERE tenant_id = CAST(:tenant_id AS UUID) AND process_id = CAST(:process_id AS UUID) AND status = 'RUNNING'
    """
)


async def claim_next(conn: AsyncConnection, tenant_id: uuid.UUID, *, opened_only: bool = False) -> Any | None:
    """Take the workspace's next queued reading (opened tenders first). Commits."""
    params = {"tenant_id": str(tenant_id), "stale": STALE_AFTER, "max_attempts": MAX_ATTEMPTS}
    await conn.execute(_GIVE_UP, params)
    row = (await conn.execute(_CLAIM, {**params, "opened_only": opened_only})).first()
    await conn.commit()
    return row


def result_json(result: ReadResult) -> str:
    data = result.as_dict()
    for item, requirement in zip(data["requirements"], result.requirements, strict=True):
        item["requirement_type"] = requirement.requirement_type
    return json.dumps(data, ensure_ascii=False, default=str)


async def run_reading(
    conn: AsyncConnection, http_client: httpx.AsyncClient, *, tenant_id: uuid.UUID, process_id: uuid.UUID,
    today: date, config: LlmConfig | None = None, limiter: TokenBucket | None = None,
) -> str:
    """Download, read and store one claimed reading. Returns its status."""
    params = {"tenant_id": str(tenant_id), "process_id": str(process_id)}
    try:
        async with tenant_session(conn, tenant_id):
            errors = await download_notices(conn, process_id, limiter=limiter)
            title = (await conn.execute(_TITLE, params)).scalar()
            own_ids = (await conn.execute(_OWN_IDS, params)).scalar() or []
            certificates = [dict(row) for row in (await conn.execute(_CERTIFICATES, params)).mappings()]
            await conn.commit()
            result = await read_requirements(
                conn, http_client, process_id=process_id, title=title, own_ids=list(own_ids), today=today,
                config=config, certificates=certificates,
            )
            status = result.status
            error = None
            if status == "NO_DOCUMENTS" and errors:
                status, error = "FAILED", "Δεν κατέβηκε η διακήρυξη: " + "; ".join(errors)
            await conn.execute(_STORE, {
                **params, "status": status, "documents_key": result.documents_key,
                "pages_total": result.pages_total, "pages_read": result.pages_read, "model": result.model,
                "input_tokens": result.input_tokens, "output_tokens": result.output_tokens,
                "result": result_json(result) if result.status == "READ" else None,
                "error": error[:ERROR_CHARS] if error else None,
            })
            await conn.commit()
            return status
    except Exception as exc:
        await conn.rollback()
        await conn.execute(_FAIL, {**params, "error": f"{type(exc).__name__}: {exc}"[:ERROR_CHARS]})
        await conn.commit()
        return "FAILED"


# --- reading ahead -----------------------------------------------------------

_RECOMMENDED_TODAY = sa.text(
    """
    SELECT count(*) FROM tender_requirement_readings
    WHERE tenant_id = CAST(:tenant_id AS UUID) AND reason = 'RECOMMENDED'
      AND requested_at >= CAST(:day_start AS TIMESTAMPTZ)
    """
)

_RECOMMEND = sa.text(
    """
    INSERT INTO tender_requirement_readings (tenant_id, process_id, status, reason, requested_at)
    SELECT verdict.tenant_id, verdict.process_id, 'QUEUED', 'RECOMMENDED', now()
    FROM tender_verdicts verdict
    JOIN business_profiles profile ON profile.tenant_id = verdict.tenant_id AND profile.company_afm IS NOT NULL
    JOIN LATERAL (
        SELECT max(a.submission_deadline) AS deadline
        FROM procurement_acts a
        JOIN source_records source ON source.id = a.source_record_id AND source.source_system = 'KHMDHS'
        WHERE a.process_id = verdict.process_id AND a.is_current AND a.act_type = 'NOTICE'
          AND source.resource_type = 'notice'
    ) notice ON notice.deadline > now() + CAST(:min_left AS INTERVAL)
    WHERE verdict.tenant_id = CAST(:tenant_id AS UUID) AND verdict.verdict IN ('GO', 'GO_WITH_PARTNER', 'CONSIDER')
      AND NOT EXISTS (
          SELECT 1 FROM tender_requirement_readings reading
          WHERE reading.tenant_id = verdict.tenant_id AND reading.process_id = verdict.process_id
      )
    ORDER BY notice.deadline, verdict.computed_at DESC
    LIMIT :limit
    ON CONFLICT (tenant_id, process_id) DO NOTHING
    """
)


async def queue_recommended(conn: AsyncConnection, tenant_id: uuid.UUID, *, now: datetime, per_day: int) -> int:
    """Queue the workspace's read-ahead readings up to the day's limit (Greek
    day). Commits."""
    day_start = datetime.combine(now.astimezone(_ATHENS).date(), datetime.min.time(), _ATHENS)
    used = (await conn.execute(
        _RECOMMENDED_TODAY, {"tenant_id": str(tenant_id), "day_start": day_start},
    )).scalar() or 0
    room = per_day - used
    if room <= 0:
        return 0
    queued = (await conn.execute(
        _RECOMMEND, {"tenant_id": str(tenant_id), "limit": room, "min_left": timedelta(days=RECOMMEND_MIN_DAYS_LEFT)},
    )).rowcount
    await conn.commit()
    return queued or 0


# --- the worker loop ---------------------------------------------------------


async def run_next_reading(
    conn: AsyncConnection, http_client: httpx.AsyncClient, *, limiter: TokenBucket | None = None,
    config: LlmConfig | None = None,
) -> str | None:
    """Claim and run one reading, an opened tender of any workspace first.
    None when there was nothing to do."""
    tenant_ids = await all_tenant_ids(conn)
    for opened_only in (True, False):
        for tenant_id in tenant_ids:
            async with tenant_session(conn, tenant_id):
                job = await claim_next(conn, tenant_id, opened_only=opened_only)
            if job is not None:
                return await run_reading(
                    conn, http_client, tenant_id=job.tenant_id, process_id=job.process_id,
                    today=datetime.now(_ATHENS).date(), config=config, limiter=limiter,
                )
    return None


async def queue_recommended_everywhere(conn: AsyncConnection, *, now: datetime, per_day: int) -> int:
    queued = 0
    for tenant_id in await all_tenant_ids(conn):
        async with tenant_session(conn, tenant_id):
            queued += await queue_recommended(conn, tenant_id, now=now, per_day=per_day)
    return queued


async def run_reading_worker(engine: AsyncEngine, *, poll_interval_seconds: float = 5.0) -> None:
    """Read queued tenders one at a time; when idle, queue read-ahead ones."""
    limiter = TokenBucket(DOWNLOADS_PER_MINUTE)
    last_recommended: datetime | None = None
    log = logging.getLogger("procintel.worker.readings")
    failures = RepeatedFailure(log, "requirement reading worker")
    async with httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=10.0)) as client:
        while True:
            status: str | None = None
            try:
                async with engine.connect() as conn:
                    status = await run_next_reading(conn, client, limiter=limiter)
                    now = datetime.now(timezone.utc)
                    idle = status is None
                    due = last_recommended is None or now - last_recommended >= RECOMMEND_EVERY
                    if idle and due and LlmConfig.from_env() is not None:
                        last_recommended = now
                        queued = await queue_recommended_everywhere(conn, now=now, per_day=recommended_per_day())
                        if queued:
                            log.info("requirement readings: queued %d to read ahead", queued)
                failures.ok()
                if status is not None:
                    log.info("requirement reading: %s", status, extra={"event": "reading_done"})
            except Exception as exc:  # noqa: BLE001 - unattended worker must recover next poll
                failures.failed(exc)
            if status is None:
                await asyncio.sleep(poll_interval_seconds)
