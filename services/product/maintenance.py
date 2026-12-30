"""Periodic feature workers and bounded historical backfill.

Run ``python -m services.product.maintenance run-once`` every 5–15 minutes.
Run ``... backfill --limit 500`` repeatedly to populate old parsed records.
No ingestion or API process is required for delivery and CRM polling.
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import hashlib
import logging
import os
import uuid

import httpx
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, insert as pg_insert
from sqlalchemy.ext.asyncio import create_async_engine

from packages.domain.tables import document_chunks, document_pages, procurement_acts, support_tickets
from packages.observability.logs import RepeatedFailure, configure_logging
from packages.observability.versions import VersionRecorder, clean_commit, current_commit, recorded_versions
from packages.tenancy import all_tenant_ids, tenant_session
from services.alerts.frameworks import evaluate_framework_watches
from services.alerts.digests import process_due_digests
from services.alerts.factory import build_delivery_channel
from services.alerts.ops_alerts import DatabaseWatch, VersionWatch
from services.bids.crm import sync_due_crm
from services.documents.retrieval import chunk_text, embed_pending_chunks
from services.documents.tables import delimited_tables, table_passages
from services.ingestion.line_items import persist_lots_and_lines

logger = logging.getLogger("procintel.maintenance")


def _did_something(result) -> bool:
    """False for results that only report zeros, so idle cycles log at DEBUG."""
    if dataclasses.is_dataclass(result) and not isinstance(result, type):
        result = dataclasses.asdict(result)
    if isinstance(result, dict):
        return any(_did_something(value) for value in result.values())
    if isinstance(result, (list, tuple, set)):
        return any(_did_something(value) for value in result)
    if isinstance(result, bool):
        return result
    if isinstance(result, (int, float)):
        return result != 0
    return result is not None


async def backfill(conn, limit: int) -> dict:
    def source_array(key):
        value = procurement_acts.c.source_details[key]
        # Historical payloads can contain JSON null or scalars. CASE avoids
        # calling jsonb_array_length on those regardless of planner evaluation order.
        return sa.case((sa.func.jsonb_typeof(value) == 'array', value), else_=sa.cast([], JSONB))

    acts = (await conn.execute(sa.select(procurement_acts).where(
        sa.or_(sa.func.jsonb_array_length(source_array('object_details')) > 0,
               sa.func.jsonb_array_length(source_array('lots')) > 0),
        sa.or_(procurement_acts.c.source_details['line_items_version'].astext.is_(None),
               procurement_acts.c.source_details['line_items_version'].astext != 'v1'),
    ).order_by(procurement_acts.c.id).limit(limit).with_for_update(skip_locked=True))).all()
    for act in acts:
        details = act.source_details or {}
        await persist_lots_and_lines(conn, act_id=act.id, source_record_id=act.source_record_id,
            lots=details['lots'] if isinstance(details.get('lots'), list) else [],
            lines=details['object_details'] if isinstance(details.get('object_details'), list) else [],
            currency=act.currency)
    pages = (await conn.execute(sa.select(document_pages).where(
        # Match Python str.strip(), including form feeds and non-breaking spaces
        # common in extracted PDFs, so empty pages cannot starve a bounded batch.
        sa.func.btrim(document_pages.c.text,
                      ' \t\n\r\v\f\x1c\x1d\x1e\x1f\x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004'
                      '\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000') != '',
        ~sa.exists(sa.select(1).where(document_chunks.c.page_id == document_pages.c.id)),
    ).order_by(document_pages.c.id).limit(limit).with_for_update(skip_locked=True))).all()
    for page in pages:
        tables = page.tables or delimited_tables(page.text)
        await conn.execute(document_pages.update().where(document_pages.c.id == page.id).values(tables=tables))
        for index, passage in enumerate(chunk_text(page.text) + table_passages(tables)):
            await conn.execute(pg_insert(document_chunks).values(
                id=uuid.uuid4(), document_id=page.document_id, page_id=page.id, page_number=page.page_number,
                chunk_index=index, text=passage, text_sha256=hashlib.sha256(passage.encode()).hexdigest(),
            ).on_conflict_do_nothing(index_elements=['page_id', 'chunk_index']))
    await conn.commit()
    return {'acts': len(acts), 'pages': len(pages)}


async def escalate_overdue(conn) -> int:
    count = 0
    for tenant in await all_tenant_ids(conn):
        async with tenant_session(conn, tenant):
            result = await conn.execute(support_tickets.update().where(
                support_tickets.c.tenant_id == tenant, support_tickets.c.status.in_(['OPEN', 'IN_PROGRESS']),
                support_tickets.c.response_due_at < sa.func.now(), support_tickets.c.escalated_at.is_(None),
            ).values(escalated_at=sa.func.now(), escalation_reason='Response SLA exceeded', priority='URGENT',
                     updated_at=sa.func.now(), version=support_tickets.c.version + 1))
            count += result.rowcount
            await conn.commit()
    return count


@dataclasses.dataclass
class VersionCheck:
    """This service's version note and the check that every service runs the
    same code (plan item 0.4). Kept across cycles."""
    recorder: VersionRecorder = dataclasses.field(default_factory=lambda: VersionRecorder('platform-maintenance'))
    watch: VersionWatch = dataclasses.field(default_factory=VersionWatch)
    api_url: str = dataclasses.field(
        default_factory=lambda: os.environ.get('PROCINTEL_API_HEALTH_URL', 'http://api:8000/health'))
    web_url: str = dataclasses.field(
        default_factory=lambda: os.environ.get('PROCINTEL_WEB_HEALTH_URL', 'http://web:3000/health'))


async def _live_commit(client: httpx.AsyncClient, url: str) -> str | None:
    try:
        response = await client.get(url, timeout=5)
        return clean_commit(response.json().get('commit')) if response.status_code == 200 else None
    except Exception:  # noqa: BLE001 - a service that does not answer reports nothing
        return None


async def check_versions(conn, client: httpx.AsyncClient, check: VersionCheck) -> None:
    """Who runs which commit: the worker and the scheduler from their rows,
    the API and the web from their /health, this service from itself."""
    await check.recorder.ensure(conn)
    versions: dict[str, str | None] = dict(await recorded_versions(conn))
    await conn.commit()
    versions['platform-maintenance'] = current_commit()
    for service, url in (('api', check.api_url), ('web', check.web_url)):
        live = await _live_commit(client, url)
        versions[service] = live if live is not None else versions.get(service)
    await check.watch.check(versions)


async def run(database_url: str, command: str, limit: int, *, versions: VersionCheck | None = None):
    engine = create_async_engine(database_url.replace('postgresql://', 'postgresql+asyncpg://', 1))
    try:
        async with engine.connect() as conn, httpx.AsyncClient(timeout=30) as client:
            if command == 'backfill':
                print(await backfill(conn, limit))
                return
            # Each service is isolated so one unavailable provider doesn't block support or alerts.
            for name, operation in [
                *([('versions', lambda: check_versions(conn, client, versions))] if versions else []),
                ('frameworks', lambda: evaluate_framework_watches(conn)),
                ('crm', lambda: sync_due_crm(conn, client, limit=limit)),
                ('embeddings', lambda: embed_pending_chunks(conn, client, limit=limit)),
                ('support', lambda: escalate_overdue(conn)),
            ]:
                try:
                    result = await operation()
                except Exception as exc:  # noqa: BLE001
                    await conn.rollback()
                    logger.error('%s: FAILED (%s)', name, type(exc).__name__,
                                 extra={'event': 'step_failed', 'step': name})
                else:
                    logger.log(logging.INFO if _did_something(result) else logging.DEBUG, '%s: %s', name, result,
                               extra={'event': 'step_finished', 'step': name})
            for tenant in await all_tenant_ids(conn):
                async with tenant_session(conn, tenant):
                    try:
                        result = await process_due_digests(conn, delivery_channel=build_delivery_channel(client))
                    except Exception as exc:  # noqa: BLE001
                        await conn.rollback()
                        logger.error('digests: FAILED (%s)', type(exc).__name__,
                                     extra={'event': 'step_failed', 'step': 'digests', 'tenant_id': str(tenant)})
                    else:
                        level = logging.INFO if getattr(result, 'digests_created', 0) else logging.DEBUG
                        logger.log(level, 'digests: %s', result,
                                   extra={'event': 'step_finished', 'step': 'digests', 'tenant_id': str(tenant)})
    finally:
        await engine.dispose()


async def run_watched_cycle(database_url: str, command: str, limit: int, *,
                            watch: DatabaseWatch, failures: RepeatedFailure,
                            versions: VersionCheck | None = None) -> bool:
    """One unattended cycle. A cycle that can't run at all (in practice: the
    database is unreachable) is logged and counted; after a few in a row the
    operator gets one alert, and the all-clear when it works again."""
    try:
        await run(database_url, command, limit, versions=versions)
    except Exception as exc:  # noqa: BLE001 - the service must outlive a database outage
        failures.failed(exc)
        await watch.failed(exc)
        return False
    failures.ok()
    await watch.ok()
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['run-once', 'run-forever', 'backfill'])
    parser.add_argument('--limit', type=int, default=100)
    parser.add_argument('--interval', type=int, default=300)
    args = parser.parse_args()
    if not os.getenv('DATABASE_URL') or not 1 <= args.limit <= 1000:
        parser.error('Set DATABASE_URL and use a limit between 1 and 1000')
    configure_logging('maintenance')

    async def execute():
        if args.command != 'run-forever':
            await run(os.environ['DATABASE_URL'], args.command, args.limit)
            return
        watch = DatabaseWatch(service='platform-maintenance',
                              threshold=int(os.environ.get('PROCINTEL_DB_DOWN_ALERT_AFTER_CYCLES', '3')))
        failures = RepeatedFailure(logger, 'maintenance cycle')
        versions = VersionCheck()
        while True:
            await run_watched_cycle(os.environ['DATABASE_URL'], args.command, args.limit,
                                    watch=watch, failures=failures, versions=versions)
            await asyncio.sleep(max(30, args.interval))
    asyncio.run(execute())


if __name__ == '__main__':
    main()
