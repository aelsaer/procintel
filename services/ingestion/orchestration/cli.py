"""Manual/scheduled CLI entrypoint.

    python -m services.ingestion.orchestration.cli run-once
    python -m services.ingestion.orchestration.cli run-daily --at 02:30 --timezone Europe/Athens
    python -m services.ingestion.orchestration.cli run-forever --poll-interval-seconds 300

`run-once` does exactly one due-job scan and exits — the shape a cron
entry, systemd timer, or Kubernetes CronJob invokes. `run-daily` waits for
one configured local wall-clock time and runs the full ingestion and
maintenance cycle once per day. `run-forever` remains available for
deployments that prefer frequent due-job polling; it never runs the web
intelligence step (competitor websites, media, ΓΕΜΗ filings), which
`run-once` and `run-daily` run last unless `--no-web-intel` is given.
Before it, they measure again the figures the answers rely on when a
measurement is due (services/analytics/recalibrate.py) unless
`--no-recalibration` is given.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from datetime import datetime, time, timedelta, timezone
from typing import Awaitable, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.ext.asyncio import create_async_engine

import httpx

from packages.observability.logs import configure_logging
from packages.observability.versions import VersionRecorder, note_version
from services.alerts.ops_alerts import default_alerter
from services.alerts.tracked import notify_tracked_changes
from services.alerts.webhook_delivery import retry_pending_deliveries
from services.analytics.opportunity_scoring import (
    score_opportunities_for_tenant,
    tenant_ids_with_business_profiles,
)
from services.analytics.recalibrate import recalibrate_due
from services.analytics.refresh import refresh_all_marts
from services.competitors.bidder_scan import scan_documents
from services.competitors.participation import backfill_winner_participations
from services.data_quality.service import run_data_quality_checks
from services.data_quality.completeness import persist_source_completeness_snapshots
from services.bids.reminders import deliver_due_reminders
from services.bids.crm import sync_due_crm
from services.documents.retrieval import embed_pending_chunks
from services.alerts.frameworks import evaluate_framework_watches
from services.alerts.digests import process_due_digests
from services.alerts.factory import build_delivery_channel
from services.exports.generate import cleanup_expired_exports
from services.geospatial.config import GeocoderConfig
from services.geospatial.service import run_pending_jobs
from services.ingestion.connectors.ckan.scheduled import (
    onboard_default_ckan_datasets,
    refresh_due_ckan_datasets,
)
from services.ingestion.connectors.ckan.catalog_manifest import refresh_curated_catalog
from services.ingestion.connectors.inspire.scheduled import (
    refresh_inspire_reference_sources,
)
from services.ingestion.connectors.anaptyxi.config import SUPPORTED_PROGRAM_PERIODS
from services.ingestion.connectors.khmdhs.references import link_acts
from services.ingestion.enrichment_worker import run_pending_enrichment_jobs
from services.ingestion.enrichment_reconciliation import (
    enqueue_process_diavgeia_search_jobs,
)
from services.intelligence.pre_tender import refresh_derived_procurement_signals
from services.intelligence.decision_makers import refresh_decision_makers
from services.intelligence.frameworks import refresh_framework_memberships
from services.intelligence.eu_benchmarking import (
    refresh_all_cross_border_matches,
    refresh_eu_benchmark_snapshots,
)
from services.product.document_tools import evaluate_all_phrase_monitors
from services.product.tender_decision import refresh_verdicts
from services.search_index.catalog import reindex_catalogs
from services.search_index.config import OpenSearchConfig
from services.web_intel.daily import DailyWebIntelBudgets, run_daily_web_intel
from services.workers.durable import run_durable_worker
from packages.tenancy import all_tenant_ids, tenant_session

from .jobs import DEFAULT_DAILY_GEMI_MAX_LOOKUPS, default_jobs
from .report import CycleReport
from .scheduler import JobRunOutcome, run_due_jobs

DEFAULT_DAILY_AT = "02:30"
DEFAULT_DAILY_TIMEZONE = "Europe/Athens"
DEFAULT_DAILY_MAX_SLEEP_SECONDS = 300.0
DEFAULT_DAILY_GEOSPATIAL_MAX_JOBS = 40000

logger = logging.getLogger("procintel.scheduler")


@dataclass(frozen=True)
class DailySchedule:
    at: time
    timezone: ZoneInfo


def parse_daily_schedule(at: str, timezone_name: str) -> DailySchedule:
    try:
        parsed_at = time.fromisoformat(at)
    except ValueError as exc:
        raise ValueError("--at must be HH:MM or HH:MM:SS") from exc
    if parsed_at.tzinfo is not None:
        raise ValueError("--at must be a local wall-clock time without an offset")
    try:
        timezone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"unknown timezone {timezone_name!r}") from exc
    return DailySchedule(at=parsed_at, timezone=timezone)


def next_daily_run(now: datetime, schedule: DailySchedule) -> datetime:
    local_now = now.astimezone(schedule.timezone)
    candidate = datetime.combine(local_now.date(), schedule.at, tzinfo=schedule.timezone)
    if candidate <= local_now:
        candidate = datetime.combine(local_now.date() + timedelta(days=1), schedule.at, tzinfo=schedule.timezone)
    return candidate


def scheduler_sleep_interval(
    now: datetime,
    target: datetime,
    *,
    max_sleep_seconds: float,
) -> float:
    if max_sleep_seconds <= 0:
        raise ValueError("max_sleep_seconds must be positive")
    return max(
        0.0,
        min(max_sleep_seconds, (target - now).total_seconds()),
    )


async def _sleep_until(
    target: datetime,
    *,
    max_sleep_seconds: float,
    now: Callable[[], datetime] | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    current_time = now or (lambda: datetime.now(target.tzinfo))
    while True:
        delay_seconds = scheduler_sleep_interval(
            current_time(),
            target,
            max_sleep_seconds=max_sleep_seconds,
        )
        if delay_seconds <= 0:
            return
        await sleep(delay_seconds)


def _to_asyncpg_url(database_url: str) -> str:
    if database_url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + database_url[len("postgresql://") :]
    return database_url


# Upper bounds for the late steps that wait on outside services (the search
# index, the embedding provider, webhooks and CRMs, mail). A step over its
# limit is stopped and reported; what it did not reach waits for the next
# night. Each runs on its own connection, so stopping it mid-query never
# leaves the cycle's connection unusable for the steps after it.
STEP_TIME_LIMITS_MINUTES: dict[str, int] = {
    "tracked tender changes": 30,
    "search catalog refresh": 90,
    "document embeddings": 60,
    "webhook delivery retries": 45,
}

# The nightly normally takes 2-3 hours; past this, the operator is told
# which step is still running.
CYCLE_OVERRUN_HOURS = 6.0


class StepTimeLimitError(Exception):
    """A nightly step ran past its limit in STEP_TIME_LIMITS_MINUTES."""


async def _within_limit(engine, step: str, body, *, cycle_conn=None):
    minutes = STEP_TIME_LIMITS_MINUTES[step]
    if cycle_conn is not None and cycle_conn.in_transaction():
        # Earlier steps commit their own work; this only ends a transaction
        # one left open, whose locks the step's own connection would wait on.
        await cycle_conn.commit()
    limit = asyncio.timeout(minutes * 60)
    try:
        async with limit:
            async with engine.connect() as step_conn:
                return await body(step_conn)
    except TimeoutError as exc:
        if not limit.expired():
            raise
        raise StepTimeLimitError(
            f"stopped after its {minutes}-minute limit; the rest waits for the next night"
        ) from exc


async def _watch_overrun(report: CycleReport, after_seconds: float) -> None:
    """Sleeps, then tells the operator the cycle is still going and where."""
    await asyncio.sleep(after_seconds)
    running = report.running_steps()
    where = ", ".join(running) if running else "between two steps"
    logger.error(
        "daily ingestion cycle: still running after %s, now in: %s",
        _hours(after_seconds),
        where,
        extra={"event": "cycle_overrun", "running_steps": running},
    )
    await default_alerter().send_async(
        "ProcIntel nightly update is taking too long",
        (
            f"The nightly update started {_hours(after_seconds)} ago and has not finished.\n"
            f"Still running: {where}.\n\n"
            "It is not stopped: a slow source or service is usually the cause, and the\n"
            "steps after it still run. Pages show yesterday's data until it ends.\n"
            "Details: docker logs docker-ingestion-scheduler-1"
        ),
        key="nightly-cycle-overrun",
    )


def _hours(seconds: float) -> str:
    hours = seconds / 3600
    return f"{hours:g} hour{'s' if hours != 1 else ''}"


def _stopped_text(outcome: JobRunOutcome) -> str:
    """One line for a window that stopped early: what was kept, where it
    stopped, and why."""
    kept = (
        f"kept {outcome.date_from}..{outcome.kept_to}"
        if outcome.kept_to is not None
        else "nothing kept"
    )
    who = "the source refused" if outcome.upstream else "failed"
    return (
        f"{kept} of {outcome.date_from}..{outcome.date_to}; "
        f"stopped on {outcome.stopped_on or outcome.date_from} ({who}): {outcome.error}"
    )


async def _run_once(
    database_url: str,
    raw_root: str,
    with_marts: bool,
    with_webhook_retries: bool = True,
    with_ckan_refresh: bool = True,
    with_geospatial: bool = True,
    with_competition: bool = True,
    with_opportunity_scoring: bool = True,
    geospatial_max_jobs: int = 12000,
    scoring_lookback_days: int = 120,
    logical_timezone: str = DEFAULT_DAILY_TIMEZONE,
    *,
    with_web_intel: bool = False,
    with_recalibration: bool = False,
    report: CycleReport | None = None,
) -> CycleReport:
    report = report if report is not None else CycleReport()
    jobs, skip_reasons = default_jobs(raw_root=raw_root)
    for reason in skip_reasons:
        report.note(reason)

    engine = create_async_engine(_to_asyncpg_url(database_url))
    try:
        async with engine.connect() as conn:
            if jobs:
                report.start("source downloads")
                outcomes = await run_due_jobs(conn, jobs, now=datetime.now(ZoneInfo(logical_timezone)))
                report.ok("source downloads", f"{len(outcomes)} job(s)")
                for outcome in outcomes:
                    job = outcome.job
                    label = f"{job.source_system}/{job.resource_type}/{job.partition_key}"
                    if outcome.ran:
                        report.ok(label, f"ran {outcome.date_from}..{outcome.date_to} -> {outcome.result}")
                    elif outcome.error:
                        report.failed(label, _stopped_text(outcome))
                    else:
                        report.skipped(label, str(outcome.skipped_reason))
            else:
                report.note("no ingestion jobs configured")

            # Before everything that reads tenders: an act without a process
            # is invisible to the analytics.
            try:
                report.start("acts grouped from their references")
                link_totals = await link_acts(conn)
                report.ok("acts grouped from their references", str(dict(link_totals)))
            except Exception as exc:  # noqa: BLE001 - downstream stages must still run
                await conn.rollback()
                report.failed("acts grouped from their references", exc)

            try:
                report.start("provider enrichment queue")
                enrichment_limit = int(
                    os.environ.get("DAILY_ENRICHMENT_MAX_JOBS", "30000")
                )
                adamchain_budget = int(
                    os.environ.get("DAILY_ADAMCHAIN_MAX_LOOKUPS", "0")
                )
                adamchain_result = await run_pending_enrichment_jobs(
                    conn,
                    raw_root=raw_root,
                    limit=max(enrichment_limit, adamchain_budget * 10),
                    providers={"KHMDHS_ADAMCHAIN"},
                    provider_budgets={
                        "KHMDHS_ADAMCHAIN": adamchain_budget,
                    },
                )
                diavgeia_search_jobs = (
                    await enqueue_process_diavgeia_search_jobs(conn)
                )
                enrichment_result = await run_pending_enrichment_jobs(
                    conn,
                    raw_root=raw_root,
                    limit=enrichment_limit,
                    providers={
                        "KHMDHS_DOCUMENT",
                        "DIAVGEIA",
                        "DIAVGEIA_SEARCH",
                        "GEMI",
                        "MEF",
                        *SUPPORTED_PROGRAM_PERIODS,
                        # Search indexing left over when the index was
                        # down during ingestion (only if it is configured).
                        *(("OPENSEARCH",) if os.environ.get("OPENSEARCH_URL") else ()),
                    },
                    provider_budgets={
                        "KHMDHS_DOCUMENT": int(
                            os.environ.get("DAILY_DOCUMENT_MAX_DOWNLOADS", "10000")
                        ),
                        "DIAVGEIA": int(
                            os.environ.get("DAILY_DIAVGEIA_MAX_LOOKUPS", "1000")
                        ),
                        "DIAVGEIA_SEARCH": int(
                            os.environ.get("DAILY_DIAVGEIA_MAX_LOOKUPS", "1000")
                        ),
                        "GEMI": int(
                            os.environ.get(
                                "DAILY_GEMI_MAX_LOOKUPS",
                                str(DEFAULT_DAILY_GEMI_MAX_LOOKUPS),
                            )
                        ),
                        "MEF": int(
                            os.environ.get("DAILY_MEF_MAX_LOOKUPS", "500")
                        ),
                        **{
                            period: int(
                                os.environ.get(
                                    "DAILY_ANAPTYXI_MAX_LOOKUPS_PER_PERIOD",
                                    "500",
                                )
                            )
                            for period in SUPPORTED_PROGRAM_PERIODS
                        },
                    },
                )
                report.note(
                    "adamChain enrichment queue: "
                    f"claimed={adamchain_result.claimed} "
                    f"succeeded={adamchain_result.succeeded} "
                    f"failed={adamchain_result.failed} "
                    f"deferred={adamchain_result.deferred}; "
                    "process Διαύγεια searches queued="
                    f"{diavgeia_search_jobs}"
                )
                report.ok(
                    "provider enrichment queue",
                    f"claimed={enrichment_result.claimed} "
                    f"succeeded={enrichment_result.succeeded} "
                    f"failed={enrichment_result.failed} "
                    f"blocked_config={enrichment_result.blocked_config} "
                    f"blocked_upstream={enrichment_result.blocked_upstream} "
                    f"deferred={enrichment_result.deferred} "
                    f"providers={enrichment_result.by_provider}"
                )
            except Exception as exc:  # noqa: BLE001 - downstream stages must still run
                await conn.rollback()
                report.failed("provider enrichment queue", exc)

            if with_ckan_refresh:
                try:
                    report.start("CKAN refresh sweep")
                    onboarded = await onboard_default_ckan_datasets(
                        conn, database_url=database_url, raw_root=raw_root
                    )
                    for dataset_id in onboarded:
                        report.note(f"CKAN/default/{dataset_id}: onboarded and validated")
                    ckan_outcomes = await refresh_due_ckan_datasets(
                        conn, database_url=database_url, raw_root=raw_root
                    )
                    for ckan_outcome in ckan_outcomes:
                        label = f"CKAN/{ckan_outcome.adapter_name}/{ckan_outcome.catalog_dataset_id}"
                        if ckan_outcome.ran:
                            report.ok(label, "refreshed")
                        elif ckan_outcome.error:
                            report.failed(label, str(ckan_outcome.error))
                        else:
                            report.skipped(label, str(ckan_outcome.skipped_reason))
                    catalog_outcomes = await refresh_curated_catalog(
                        conn,
                        raw_root=raw_root,
                    )
                    for catalog_outcome in catalog_outcomes:
                        label = f"DATA_GOV_GR/catalog/{catalog_outcome.dataset_id}"
                        if catalog_outcome.error:
                            report.failed(label, str(catalog_outcome.error))
                        else:
                            report.ok(label, catalog_outcome.status.lower())
                    report.ok(
                        "CKAN refresh sweep",
                        f"datasets={len(ckan_outcomes)} catalog entries={len(catalog_outcomes)}",
                    )
                except Exception as exc:  # noqa: BLE001 - downstream stages must still run
                    await conn.rollback()
                    report.failed("CKAN refresh sweep", exc)

            try:
                report.start("INSPIRE references")
                inspire_result = await refresh_inspire_reference_sources(
                    conn,
                    raw_root=raw_root,
                )
                report.ok(
                    "INSPIRE references",
                    f"ktimatologio={inspire_result.ktimatologio.status} "
                    f"http={inspire_result.ktimatologio.http_status} "
                    f"layers={inspire_result.ktimatologio.layer_count} "
                    f"csw_records={inspire_result.catalog.records_seen} "
                    f"csw_services={inspire_result.catalog.services_discovered} "
                    f"csw_available={inspire_result.catalog.available} "
                    f"selected_layers={sum(1 for layer in inspire_result.selected_layers if layer.status == 'AVAILABLE')} "
                    f"nuts_rows={inspire_result.nuts.rows_written} "
                    f"postal_codes={inspire_result.postal_nuts.postal_codes}"
                )
            except Exception as exc:  # noqa: BLE001 - downstream stages must still run
                await conn.rollback()
                report.failed("INSPIRE references", exc)

            if with_competition:
                try:
                    report.start("competition facts")
                    winner_seen, winner_inserted = await backfill_winner_participations(conn)
                    report.ok("competition facts", f"considered={winner_seen} inserted={winner_inserted}")
                except Exception as exc:  # noqa: BLE001 - downstream stages must still run
                    await conn.rollback()
                    report.failed("competition facts", exc)
                try:
                    report.start("bidder lists in award decisions")
                    bidder_totals = await scan_documents(conn, limit=int(os.environ.get("DAILY_BIDDER_SCAN_DOCUMENTS", "20000")))
                    report.ok("bidder lists in award decisions", str(dict(bidder_totals)))
                except Exception as exc:  # noqa: BLE001 - downstream stages must still run
                    await conn.rollback()
                    report.failed("bidder lists in award decisions", exc)

            if with_geospatial:
                try:
                    report.start("geospatial queue")
                    geocoder_config = GeocoderConfig.from_env()
                    geo_outcomes = await run_pending_jobs(
                        conn,
                        batch_size=geospatial_max_jobs,
                        geocoder_config=geocoder_config,
                    )
                    geo_counts: dict[str, int] = {}
                    for outcome in geo_outcomes:
                        geo_counts[outcome.status] = geo_counts.get(outcome.status, 0) + 1
                    report.ok("geospatial queue", f"processed={len(geo_outcomes)} statuses={geo_counts}")
                except Exception as exc:  # noqa: BLE001 - downstream stages must still run
                    await conn.rollback()
                    report.failed("geospatial queue", exc)

            try:
                report.start("data quality")
                quality_result = await run_data_quality_checks(
                    conn,
                    date_from=(
                        datetime.now(ZoneInfo(logical_timezone)).date()
                        - timedelta(days=7)
                    ),
                    date_to=datetime.now(ZoneInfo(logical_timezone)).date(),
                )
                report.ok(
                    "data quality",
                    f"opened={quality_result.issues_opened} "
                    f"resolved={quality_result.issues_resolved} "
                    f"invalid_dates_repaired={quality_result.invalid_dates_repaired} "
                    f"placeholders_quarantined={quality_result.placeholders_quarantined} "
                    f"by_code={quality_result.by_code}"
                )
            except Exception as exc:  # noqa: BLE001 - marts can still refresh from existing data
                await conn.rollback()
                report.failed("data quality", exc)

            try:
                report.start("source completeness")
                completeness = await persist_source_completeness_snapshots(conn)
                statuses = {
                    assessment.source_system: assessment.status
                    for assessment in completeness
                }
                report.ok("source completeness", str(statuses))
            except Exception as exc:  # noqa: BLE001 - marts can still refresh from existing data
                await conn.rollback()
                report.failed("source completeness", exc)

            try:
                report.start("buyer stakeholders")
                stakeholder_counts = await refresh_decision_makers(conn)
                report.ok("buyer stakeholders", str(stakeholder_counts))
            except Exception as exc:  # noqa: BLE001 - marts can still refresh from existing data
                await conn.rollback()
                report.failed("buyer stakeholders", exc)

            try:
                report.start("framework memberships")
                framework_memberships = await refresh_framework_memberships(conn)
                report.ok("framework memberships", f"upserted={framework_memberships}")
            except Exception as exc:  # noqa: BLE001 - marts can still refresh from existing data
                await conn.rollback()
                report.failed("framework memberships", exc)

            try:
                report.start("document phrase monitors")
                phrase_results: dict[str, int] = {}
                for tenant_id in await all_tenant_ids(conn):
                    async with tenant_session(conn, tenant_id):
                        tenant_results = await evaluate_all_phrase_monitors(conn)
                    for key, value in tenant_results.items():
                        phrase_results[key] = phrase_results.get(key, 0) + value
                report.ok("document phrase monitors", str(phrase_results))
            except Exception as exc:  # noqa: BLE001 - marts can still refresh from existing data
                await conn.rollback()
                report.failed("document phrase monitors", exc)

            try:
                report.start("European intelligence")
                benchmark_days = int(os.environ.get("TED_BENCHMARK_LOOKBACK_DAYS", "365"))
                today = datetime.now(ZoneInfo(logical_timezone)).date()
                benchmark_count = await refresh_eu_benchmark_snapshots(
                    conn,
                    date_from=today - timedelta(days=benchmark_days),
                    date_to=today,
                    snapshot_date=today,
                )
                cross_border_runs = []
                for tenant_id in await all_tenant_ids(conn):
                    async with tenant_session(conn, tenant_id):
                        cross_border_runs.extend(
                            await refresh_all_cross_border_matches(conn, as_of=today)
                        )
                report.ok(
                    "European intelligence",
                    f"cohorts={benchmark_count} "
                    f"tenants={len(cross_border_runs)} "
                    f"matches={sum(run.matches_written for run in cross_border_runs)}"
                )
            except Exception as exc:  # noqa: BLE001 - marts can still refresh from existing data
                await conn.rollback()
                report.failed("European intelligence", exc)

            # After every source of acts (ΚΗΜΔΗΣ, Διαύγεια, TED) and the
            # linking, so a change stored tonight is alerted tonight (1.4).
            try:
                report.start("tracked tender changes")

                async def _tracked(step_conn):
                    async with httpx.AsyncClient(timeout=10.0) as client:
                        return await notify_tracked_changes(
                            step_conn, delivery_channel=build_delivery_channel(client)
                        )

                tracked = await _within_limit(engine, "tracked tender changes", _tracked, cycle_conn=conn)
                detail = (f"tenders={tracked.tenders} first_checks={tracked.first_checks} "
                          f"changes={tracked.changes} alerts={tracked.alerts} rules_made={tracked.rules_made} "
                          f"kinds={tracked.by_kind}")
                if tracked.failed:
                    report.failed("tracked tender changes", f"{tracked.failed} tender(s) failed; {detail}")
                else:
                    report.ok("tracked tender changes", detail)
            except Exception as exc:  # noqa: BLE001 - the rest of the cycle must still run
                await conn.rollback()
                report.failed("tracked tender changes", exc)

            if with_marts:
                try:
                    report.start("mart refresh")
                    mart_outcomes = await refresh_all_marts(conn)
                    if not mart_outcomes:
                        report.skipped("mart refresh", "already in progress elsewhere")
                    for outcome in mart_outcomes:
                        if outcome.succeeded:
                            report.note(f"mart {outcome.mart_name}: OK")
                        else:
                            report.failed(f"mart {outcome.mart_name}", str(outcome.error))
                    if mart_outcomes:
                        refreshed = sum(1 for outcome in mart_outcomes if outcome.succeeded)
                        report.ok("mart refresh", f"refreshed={refreshed} of {len(mart_outcomes)}")
                except Exception as exc:  # noqa: BLE001 - scoring and delivery must still run
                    await conn.rollback()
                    report.failed("mart refresh", exc)

            try:
                report.start("pre-tender signals")
                signal_result = await refresh_derived_procurement_signals(conn)
                report.ok(
                    "pre-tender signals",
                    f"early={signal_result.early_requests} "
                    f"expiring={signal_result.expiring_contracts}"
                )
            except Exception as exc:  # noqa: BLE001 - scoring and delivery must still run
                await conn.rollback()
                report.failed("pre-tender signals", exc)

            if with_opportunity_scoring:
                try:
                    report.start("tenant opportunity scoring")
                    tenant_ids = await all_tenant_ids(conn)
                    total_scores = 0
                    total_verdicts = 0
                    scored_tenants = 0
                    for tenant_id in tenant_ids:
                        async with tenant_session(conn, tenant_id):
                            profile_tenant_ids = await tenant_ids_with_business_profiles(conn)
                            if not profile_tenant_ids:
                                continue
                            score_result = await score_opportunities_for_tenant(
                                conn,
                                tenant_id=tenant_id,
                                lookback_days=scoring_lookback_days,
                            )
                            total_verdicts += await refresh_verdicts(conn, tenant_id)
                        total_scores += score_result.scores_written
                        scored_tenants += 1
                    report.ok("tenant opportunity scoring", f"tenants={scored_tenants} scores={total_scores} verdicts={total_verdicts}")
                except Exception as exc:  # noqa: BLE001 - delivery must still run
                    await conn.rollback()
                    report.failed("tenant opportunity scoring", exc)

            try:
                search_config = OpenSearchConfig.from_env()
            except RuntimeError as exc:
                report.skipped("search catalog refresh", f"inactive: {exc}")
            else:
                try:
                    report.start("search catalog refresh")

                    async def _catalogs(step_conn, search_config=search_config):
                        async with httpx.AsyncClient(
                            timeout=search_config.request_timeout_seconds
                        ) as search_client:
                            return await reindex_catalogs(
                                step_conn,
                                search_client,
                                search_config,
                            )

                    catalog_result = await _within_limit(engine, "search catalog refresh", _catalogs, cycle_conn=conn)
                    report.ok("search catalog refresh", f"indexed={catalog_result.counts}")
                except Exception as exc:  # noqa: BLE001 - delivery must still run
                    await conn.rollback()
                    report.failed("search catalog refresh", exc)

            if with_webhook_retries:
                try:
                    report.start("document embeddings")

                    async def _embeddings(step_conn):
                        async with httpx.AsyncClient(timeout=30.0) as embedding_client:
                            return await embed_pending_chunks(step_conn, embedding_client)

                    report.ok(
                        "document embeddings",
                        str(await _within_limit(engine, "document embeddings", _embeddings, cycle_conn=conn)),
                    )
                except StepTimeLimitError as exc:
                    report.failed("document embeddings", exc)
                except Exception as exc:  # noqa: BLE001
                    await conn.rollback()
                    report.failed("document embeddings", type(exc).__name__)
                try:
                    report.start("webhook delivery retries")

                    async def _deliveries(step_conn):
                        retried = 0
                        async with httpx.AsyncClient(timeout=10.0) as client:
                            report.note(f"framework alerts: {await evaluate_framework_watches(step_conn)}")
                            for tenant_id in await all_tenant_ids(step_conn):
                                async with tenant_session(step_conn, tenant_id):
                                    retried += await retry_pending_deliveries(step_conn, client)
                                    await process_due_digests(
                                        step_conn, delivery_channel=build_delivery_channel(client)
                                    )
                            # This service performs its own RLS-aware tenant sweep.
                            # Running it inside the loop above repeats all work once
                            # for every tenant and can overcount failed deliveries.
                            reminder_counts = await deliver_due_reminders(step_conn, client)
                            report.note(f"CRM synchronization: {await sync_due_crm(step_conn, client)}")
                        return retried, reminder_counts

                    retried, reminder_counts = await _within_limit(
                        engine, "webhook delivery retries", _deliveries, cycle_conn=conn
                    )
                    report.ok("webhook delivery retries", f"processed={retried}")
                    report.note(f"bid reminders: {reminder_counts}")
                except Exception as exc:  # noqa: BLE001 - report without hiding the completed ingestion
                    await conn.rollback()
                    report.failed("webhook delivery retries", exc)

            try:
                report.start("expired exports")
                expired_exports = 0
                for tenant_id in await all_tenant_ids(conn):
                    async with tenant_session(conn, tenant_id):
                        expired_exports += await cleanup_expired_exports(conn)
                report.ok("expired exports", f"cleaned={expired_exports}")
            except Exception as exc:  # noqa: BLE001 - maintenance must not hide completed ingestion
                await conn.rollback()
                report.failed("expired exports", exc)

        # After delivery, so a long measurement never holds up alerts; after
        # the marts, because the periods come from process_rollups. The
        # verdicts stored tonight used the figures in use; pages opened from
        # now on use the new ones.
        if with_recalibration:
            report.start("recalibration")
            try:
                await recalibrate_due(engine)
            except Exception as exc:  # noqa: BLE001 - keep the cycle's outcome
                report.failed("recalibration", exc)
            else:
                report.ok("recalibration")

        # Last, so slow public websites never hold up alerts and delivery;
        # after the marts, because the companies come from process_rollups.
        if with_web_intel:
            report.start("web intel")
            try:
                await run_daily_web_intel(engine, DailyWebIntelBudgets.from_env())
            except Exception as exc:  # noqa: BLE001 - keep the cycle's outcome
                report.failed("web intel", exc)
            else:
                report.ok("web intel")
    finally:
        await engine.dispose()
    report.finish()
    return report


async def _run_forever(
    database_url: str,
    raw_root: str,
    poll_interval_seconds: float,
    with_marts: bool,
    with_webhook_retries: bool = True,
    with_ckan_refresh: bool = True,
    logical_timezone: str = DEFAULT_DAILY_TIMEZONE,
) -> None:
    while True:
        await _run_once(
            database_url,
            raw_root,
            with_marts,
            with_webhook_retries,
            with_ckan_refresh,
            logical_timezone=logical_timezone,
        )
        await asyncio.sleep(poll_interval_seconds)


async def _report_cycle(report: CycleReport | None) -> None:
    """E-mail the operator when steps failed (see services/alerts/ops_alerts.py)."""
    if report is None or not report.failures:
        return
    subject, body = report.alert_text()
    await default_alerter().send_async(subject, body, key="nightly-steps-failed")


# Present while an unattended cycle runs, so a deploy can refuse to restart
# the scheduler mid-cycle (infra/server/deploy.sh). The cycle runs inside the
# scheduler's own process, so there is no separate process to look for.
CYCLE_MARKER = Path(os.environ.get("PROCINTEL_CYCLE_MARKER", "/tmp/procintel-nightly-running"))


def _mark_cycle(running: bool) -> None:
    try:
        if running:
            CYCLE_MARKER.write_text(datetime.now(timezone.utc).isoformat(timespec="seconds") + "\n")
        else:
            CYCLE_MARKER.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("could not %s the cycle marker %s: %s", "write" if running else "remove",
                       CYCLE_MARKER, exc, extra={"event": "cycle_marker_failed"})


async def _note_scheduler_version(database_url: str, recorder: VersionRecorder) -> None:
    if recorder.recorded:
        return
    engine = create_async_engine(_to_asyncpg_url(database_url))
    try:
        await note_version(engine, recorder)
    finally:
        await engine.dispose()


async def _run_scheduled_cycle(*args, **kwargs) -> CycleReport | None:
    """One unattended cycle. A crash is logged and alerted, never raised, so
    the scheduler stays alive for the next day."""
    _mark_cycle(True)
    report = CycleReport()
    overrun = asyncio.create_task(_watch_overrun(report, CYCLE_OVERRUN_HOURS * 3600))
    try:
        report = await _run_once(*args, **kwargs, report=report)
    except Exception as exc:  # noqa: BLE001 - keep the unattended scheduler alive for the next day
        logger.exception(
            "daily ingestion cycle: FAILED -> %s: %s",
            type(exc).__name__,
            exc,
            extra={"event": "cycle_crashed"},
        )
        await default_alerter().send_async(
            "ProcIntel nightly update stopped",
            (
                f"The nightly update stopped at {datetime.now().astimezone().isoformat(timespec='minutes')}"
                f" with {type(exc).__name__}: {exc}\n\n"
                "It runs again at the next scheduled time. If the database was down, start\n"
                "docker-postgres-1 first.\n"
                "Details: docker logs docker-ingestion-scheduler-1"
            ),
            key="nightly-cycle-stopped",
        )
        return None
    finally:
        overrun.cancel()
        _mark_cycle(False)
    await _report_cycle(report)
    return report


async def _run_daily(
    database_url: str,
    raw_root: str,
    schedule: DailySchedule,
    with_marts: bool,
    with_webhook_retries: bool,
    with_ckan_refresh: bool,
    with_geospatial: bool,
    with_competition: bool,
    with_opportunity_scoring: bool,
    geospatial_max_jobs: int,
    scoring_lookback_days: int,
    run_immediately: bool,
    max_sleep_seconds: float,
    with_web_intel: bool = True,
    *,
    with_recalibration: bool = True,
) -> None:
    # A marker left by a cycle this process did not finish (killed, or the
    # container restarted) is not a running cycle.
    _mark_cycle(False)
    version = VersionRecorder("ingestion-scheduler")
    await _note_scheduler_version(database_url, version)
    if run_immediately:
        await _run_scheduled_cycle(
            database_url,
            raw_root,
            with_marts,
            with_webhook_retries,
            with_ckan_refresh,
            with_geospatial,
            with_competition,
            with_opportunity_scoring,
            geospatial_max_jobs,
            scoring_lookback_days,
            str(schedule.timezone),
            with_web_intel=with_web_intel,
            with_recalibration=with_recalibration,
        )

    while True:
        now = datetime.now(schedule.timezone)
        next_run = next_daily_run(now, schedule)
        delay_seconds = max(0.0, (next_run - now).total_seconds())
        logger.info(
            "next daily ingestion: %s (%.0fs)",
            next_run.isoformat(),
            delay_seconds,
            extra={"event": "next_run", "next_run": next_run.isoformat()},
        )
        await _sleep_until(
            next_run,
            max_sleep_seconds=max_sleep_seconds,
        )
        await _note_scheduler_version(database_url, version)
        await _run_scheduled_cycle(
            database_url,
            raw_root,
            with_marts,
            with_webhook_retries,
            with_ckan_refresh,
            with_geospatial,
            with_competition,
            with_opportunity_scoring,
            geospatial_max_jobs,
            scoring_lookback_days,
            str(schedule.timezone),
            with_web_intel=with_web_intel,
            with_recalibration=with_recalibration,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subparsers = parser.add_subparsers(dest="command", required=True)

    for name in ("run-once", "run-daily", "run-forever", "run-worker"):
        sub = subparsers.add_parser(name)
        sub.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
        sub.add_argument("--raw-root", default=os.environ.get("RAW_STORE_ROOT", "./raw"))
        sub.add_argument("--no-marts", action="store_true", help="skip the analytics-mart refresh pass")
        sub.add_argument(
            "--no-webhook-retries", action="store_true", help="skip the pending-webhook-delivery retry sweep"
        )
        sub.add_argument(
            "--no-ckan-refresh", action="store_true", help="skip the due-check/refresh sweep over onboarded CKAN datasets"
        )
        sub.add_argument("--no-geospatial", action="store_true", help="skip processing queued geospatial jobs")
        sub.add_argument("--no-competition", action="store_true", help="skip winner/competition fact reconciliation")
        sub.add_argument(
            "--no-opportunity-scoring",
            action="store_true",
            help="skip recomputing tenant-relative opportunity scores",
        )
        sub.add_argument(
            "--no-web-intel",
            action="store_true",
            help="skip the competitor website, media and ΓΕΜΗ filings step (run-once and run-daily)",
        )
        sub.add_argument(
            "--no-recalibration",
            action="store_true",
            help="skip measuring again the figures the answers rely on (run-once and run-daily)",
        )
        sub.add_argument(
            "--geospatial-max-jobs",
            type=int,
            default=int(
                os.environ.get(
                    "DAILY_GEOSPATIAL_MAX_JOBS",
                    str(DEFAULT_DAILY_GEOSPATIAL_MAX_JOBS),
                )
            ),
        )
        sub.add_argument(
            "--scoring-lookback-days",
            type=int,
            default=int(os.environ.get("DAILY_SCORING_LOOKBACK_DAYS", "120")),
        )
        sub.add_argument(
            "--timezone",
            default=os.environ.get("DAILY_INGEST_TIMEZONE", DEFAULT_DAILY_TIMEZONE),
            help="IANA timezone used for source date windows",
        )
        if name == "run-daily":
            sub.add_argument(
                "--at",
                default=os.environ.get("DAILY_INGEST_AT", DEFAULT_DAILY_AT),
                help="daily local wall-clock time (HH:MM)",
            )
            sub.add_argument(
                "--run-immediately",
                action="store_true",
                help="run once at startup before waiting for the configured time",
            )
            sub.add_argument(
                "--max-sleep-seconds",
                type=float,
                default=float(
                    os.environ.get(
                        "DAILY_SCHEDULER_MAX_SLEEP_SECONDS",
                        str(DEFAULT_DAILY_MAX_SLEEP_SECONDS),
                    )
                ),
                help="maximum wait before recomputing wall-clock time",
            )
        if name in {"run-forever", "run-worker"}:
            sub.add_argument("--poll-interval-seconds", type=float, default=300.0)

    args = parser.parse_args()
    configure_logging("worker" if args.command == "run-worker" else "scheduler")
    if not args.database_url:
        parser.error("--database-url or $DATABASE_URL is required")
    if args.geospatial_max_jobs <= 0:
        parser.error("--geospatial-max-jobs must be positive")
    if args.scoring_lookback_days < 0:
        parser.error("--scoring-lookback-days must be non-negative")
    if getattr(args, "max_sleep_seconds", DEFAULT_DAILY_MAX_SLEEP_SECONDS) <= 0:
        parser.error("--max-sleep-seconds must be positive")

    try:
        schedule = parse_daily_schedule(
            getattr(args, "at", DEFAULT_DAILY_AT),
            args.timezone,
        )
    except ValueError as exc:
        parser.error(str(exc))

    if args.command == "run-once":
        asyncio.run(
            _run_once(
                args.database_url,
                args.raw_root,
                not args.no_marts,
                not args.no_webhook_retries,
                not args.no_ckan_refresh,
                not args.no_geospatial,
                not args.no_competition,
                not args.no_opportunity_scoring,
                args.geospatial_max_jobs,
                args.scoring_lookback_days,
                args.timezone,
                with_web_intel=not args.no_web_intel,
                with_recalibration=not args.no_recalibration,
            )
        )
    elif args.command == "run-daily":
        asyncio.run(
            _run_daily(
                args.database_url,
                args.raw_root,
                schedule,
                not args.no_marts,
                not args.no_webhook_retries,
                not args.no_ckan_refresh,
                not args.no_geospatial,
                not args.no_competition,
                not args.no_opportunity_scoring,
                args.geospatial_max_jobs,
                args.scoring_lookback_days,
                args.run_immediately,
                args.max_sleep_seconds,
                not args.no_web_intel,
                with_recalibration=not args.no_recalibration,
            )
        )
    elif args.command == "run-forever":
        asyncio.run(
            _run_forever(
                args.database_url,
                args.raw_root,
                args.poll_interval_seconds,
                not args.no_marts,
                not args.no_webhook_retries,
                not args.no_ckan_refresh,
                args.timezone,
            )
        )
    elif args.command == "run-worker":
        asyncio.run(
            run_durable_worker(
                args.database_url,
                raw_root=args.raw_root,
                poll_interval_seconds=args.poll_interval_seconds,
            )
        )


if __name__ == "__main__":
    main()
