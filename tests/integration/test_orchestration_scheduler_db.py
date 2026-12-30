"""`run_due_jobs` against a real Postgres instance — the advisory-locking
and watermark-advancing mechanics `compute_window`'s unit tests can't
exercise on their own.

Skipped automatically unless $DATABASE_URL is set.
"""

import os
import uuid
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from packages.domain.tables import connector_runs, source_cursors
from packages.source_clients.retry import RateLimitedError
from services.ingestion.orchestration.scheduler import ScheduledJob, run_due_jobs

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL not set — see module docstring")


def _asyncpg_url() -> str:
    url = DATABASE_URL
    if url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + url[len("postgresql://") :]
    return url


async def _cleanup(conn, source_system: str) -> None:
    await conn.execute(source_cursors.delete().where(source_cursors.c.source_system == source_system))
    await conn.execute(connector_runs.delete().where(connector_runs.c.source_system == source_system))
    await conn.commit()


async def test_run_advances_cursor_and_records_a_connector_run():
    calls: list[tuple] = []

    async def run_window(conn, date_from, date_to):
        calls.append((date_from, date_to))
        return {"pages_fetched": 2, "records_fetched": 5, "records_upserted": 3}

    job = ScheduledJob(
        source_system="TEST_SOURCE_A",
        resource_type="ALL",
        partition_key="GLOBAL",
        window_days=30,
        backfill_start_date=date(2024, 1, 1),
        min_interval=timedelta(hours=1),
        run_window=run_window,
        chunk_days=30,  # the whole window in one call
    )

    engine = create_async_engine(_asyncpg_url())
    try:
        async with engine.connect() as conn:
            await _cleanup(conn, job.source_system)
            try:
                outcomes = await run_due_jobs(conn, [job], now=datetime(2025, 6, 15, tzinfo=timezone.utc))
                assert len(outcomes) == 1
                assert outcomes[0].ran is True
                assert outcomes[0].date_from == date(2024, 1, 1)
                assert outcomes[0].date_to == date(2024, 1, 30)
                assert calls == [(date(2024, 1, 1), date(2024, 1, 30))]

                cursor_row = (
                    await conn.execute(
                        select(source_cursors).where(source_cursors.c.source_system == job.source_system)
                    )
                ).one()
                assert cursor_row.cursor_value == {"last_ingested_date": "2024-01-30"}
                assert cursor_row.last_success_at is not None
                assert cursor_row.last_error is None

                run_row = (
                    await conn.execute(
                        select(connector_runs).where(connector_runs.c.source_system == job.source_system)
                    )
                ).one()
                assert run_row.status == "SUCCEEDED"
                assert run_row.records_upserted == 3
                assert run_row.triggered_by == "SCHEDULE"

                # Immediately re-running is a no-op: still within min_interval of the just-recorded success.
                outcomes_again = await run_due_jobs(conn, [job], now=datetime(2025, 6, 15, 0, 30, tzinfo=timezone.utc))
                assert outcomes_again[0].ran is False
                assert outcomes_again[0].skipped_reason == "not due"
            finally:
                await _cleanup(conn, job.source_system)
    finally:
        await engine.dispose()


async def test_a_failing_run_window_records_the_error_without_advancing_the_cursor():
    async def failing_run_window(conn, date_from, date_to):
        raise RuntimeError("upstream API exploded")

    job = ScheduledJob(
        source_system="TEST_SOURCE_B",
        resource_type="ALL",
        partition_key="GLOBAL",
        window_days=30,
        backfill_start_date=date(2024, 1, 1),
        min_interval=timedelta(hours=1),
        run_window=failing_run_window,
    )

    engine = create_async_engine(_asyncpg_url())
    try:
        async with engine.connect() as conn:
            await _cleanup(conn, job.source_system)
            try:
                outcomes = await run_due_jobs(conn, [job], now=datetime(2025, 6, 15, tzinfo=timezone.utc))
                assert outcomes[0].ran is False
                assert "upstream API exploded" in outcomes[0].error

                cursor_row = (
                    await conn.execute(
                        select(source_cursors).where(source_cursors.c.source_system == job.source_system)
                    )
                ).one()
                assert cursor_row.last_success_at is None  # never advanced
                assert cursor_row.cursor_value == {}
                assert cursor_row.last_error == {
                    "message": "upstream API exploded",
                    "stopped_on": "2024-01-01",
                    "upstream": False,
                }
                assert outcomes[0].stopped_on == date(2024, 1, 1)
                assert outcomes[0].kept_to is None
                assert outcomes[0].upstream is False

                run_row = (
                    await conn.execute(
                        select(connector_runs).where(connector_runs.c.source_system == job.source_system)
                    )
                ).one()
                assert run_row.status == "FAILED"
            finally:
                await _cleanup(conn, job.source_system)
    finally:
        await engine.dispose()


async def test_a_database_failure_is_rolled_back_before_recording_run_state():
    async def failing_run_window(conn, date_from, date_to):
        await conn.execute(sa.text("SELECT * FROM table_that_does_not_exist_for_scheduler_test"))
        return {}

    job = ScheduledJob(
        source_system="TEST_SOURCE_ABORTED_TRANSACTION",
        resource_type="ALL",
        partition_key="GLOBAL",
        window_days=1,
        backfill_start_date=date(2025, 1, 1),
        min_interval=timedelta(hours=1),
        run_window=failing_run_window,
    )

    engine = create_async_engine(_asyncpg_url())
    try:
        async with engine.connect() as conn:
            await _cleanup(conn, job.source_system)
            try:
                outcomes = await run_due_jobs(conn, [job], now=datetime(2025, 6, 15, tzinfo=timezone.utc))
                assert outcomes[0].ran is False
                cursor_row = (
                    await conn.execute(
                        select(source_cursors).where(source_cursors.c.source_system == job.source_system)
                    )
                ).one()
                assert cursor_row.last_success_at is None
                assert "table_that_does_not_exist" in cursor_row.last_error["message"]
                run_row = (
                    await conn.execute(
                        select(connector_runs).where(connector_runs.c.source_system == job.source_system)
                    )
                ).one()
                assert run_row.status == "FAILED"
            finally:
                await _cleanup(conn, job.source_system)
    finally:
        await engine.dispose()


async def test_partial_core_failure_does_not_advance_cursor_but_preserves_failure_details():
    async def partial_run_window(conn, date_from, date_to):
        return {
            "pages_fetched": 1,
            "records_fetched": 3,
            "records_upserted": 2,
            "records_failed": 1,
            "record_failures": [
                {"adam": "BAD-ADAM", "stage": "ingest", "error": "IntegrityError"}
            ],
        }

    job = ScheduledJob(
        source_system="TEST_SOURCE_PARTIAL_CORE",
        resource_type="ALL",
        partition_key="GLOBAL",
        window_days=2,
        backfill_start_date=date(2026, 7, 28),
        min_interval=timedelta(hours=1),
        run_window=partial_run_window,
    )
    engine = create_async_engine(_asyncpg_url())
    try:
        async with engine.connect() as conn:
            await _cleanup(conn, job.source_system)
            try:
                outcomes = await run_due_jobs(
                    conn,
                    [job],
                    now=datetime(2026, 7, 29, tzinfo=timezone.utc),
                )
                assert outcomes[0].ran is True
                cursor_row = (
                    await conn.execute(
                        select(source_cursors).where(
                            source_cursors.c.source_system == job.source_system
                        )
                    )
                ).one()
                assert cursor_row.cursor_value == {}
                assert cursor_row.last_success_at is None
                # one failed record on each of the two days
                assert cursor_row.last_error["core_failures"] == 2

                run_rows = (
                    await conn.execute(
                        select(connector_runs)
                        .where(connector_runs.c.source_system == job.source_system)
                        .order_by(connector_runs.c.partition_key)
                    )
                ).all()
                assert [row.partition_key for row in run_rows] == [
                    "2026-07-28:2026-07-28",
                    "2026-07-29:2026-07-29",
                ]
                assert {row.status for row in run_rows} == {"PARTIAL"}
                assert run_rows[0].error["failures"][0]["adam"] == "BAD-ADAM"
            finally:
                await _cleanup(conn, job.source_system)
    finally:
        await engine.dispose()


async def test_enrichment_only_partial_advances_primary_source_cursor():
    async def enrichment_partial_run_window(conn, date_from, date_to):
        return {
            "pages_fetched": 1,
            "records_fetched": 2,
            "records_upserted": 2,
            "records_failed": 0,
            "enrichment_failed": 1,
            "enrichment_failures": [
                {"provider": "MEF", "adam": "A1", "error": "ReadTimeout"}
            ],
        }

    job = ScheduledJob(
        source_system="TEST_SOURCE_PARTIAL_ENRICHMENT",
        resource_type="ALL",
        partition_key="GLOBAL",
        window_days=2,
        backfill_start_date=date(2026, 7, 28),
        min_interval=timedelta(hours=1),
        run_window=enrichment_partial_run_window,
    )
    engine = create_async_engine(_asyncpg_url())
    try:
        async with engine.connect() as conn:
            await _cleanup(conn, job.source_system)
            try:
                await run_due_jobs(
                    conn,
                    [job],
                    now=datetime(2026, 7, 29, tzinfo=timezone.utc),
                )
                cursor_row = (
                    await conn.execute(
                        select(source_cursors).where(
                            source_cursors.c.source_system == job.source_system
                        )
                    )
                ).one()
                assert cursor_row.cursor_value == {
                    "last_ingested_date": "2026-07-29"
                }
                assert cursor_row.last_success_at is not None
                # one failed lookup on each of the two days
                assert cursor_row.last_error["enrichment_failures"] == 2
            finally:
                await _cleanup(conn, job.source_system)
    finally:
        await engine.dispose()


async def test_concurrent_schedulers_do_not_double_run_the_same_partition():
    """Two connections racing for the same (source, resource, partition):
    the second must see the advisory lock held and skip, not run
    concurrently with the first."""
    run_started = False
    run_finished = False

    async def slow_run_window(conn, date_from, date_to):
        nonlocal run_started, run_finished
        run_started = True
        import asyncio

        await asyncio.sleep(0.3)
        run_finished = True
        return {"pages_fetched": 1, "records_fetched": 1, "records_upserted": 1}

    job = ScheduledJob(
        source_system="TEST_SOURCE_C",
        resource_type="ALL",
        partition_key="GLOBAL",
        window_days=30,
        backfill_start_date=date(2024, 1, 1),
        min_interval=timedelta(hours=1),
        run_window=slow_run_window,
        chunk_days=30,
    )

    engine = create_async_engine(_asyncpg_url())
    try:
        async with engine.connect() as setup_conn:
            await _cleanup(setup_conn, job.source_system)

        import asyncio

        async def _first_runner():
            async with engine.connect() as conn:
                return await run_due_jobs(conn, [job], now=datetime(2025, 6, 15, tzinfo=timezone.utc))

        async def _second_runner():
            await asyncio.sleep(0.05)  # let the first one grab the lock first
            async with engine.connect() as conn:
                return await run_due_jobs(conn, [job], now=datetime(2025, 6, 15, tzinfo=timezone.utc))

        first_outcomes, second_outcomes = await asyncio.gather(_first_runner(), _second_runner())

        assert first_outcomes[0].ran is True
        assert second_outcomes[0].ran is False
        assert second_outcomes[0].skipped_reason == "locked by another scheduler"

        async with engine.connect() as conn:
            await _cleanup(conn, job.source_system)
    finally:
        await engine.dispose()


async def _cursor(conn, source_system: str, partition_key: str = "GLOBAL"):
    return (
        await conn.execute(
            select(source_cursors).where(
                source_cursors.c.source_system == source_system,
                source_cursors.c.partition_key == partition_key,
            )
        )
    ).one()


async def _runs(conn, source_system: str):
    return (
        await conn.execute(
            select(connector_runs)
            .where(connector_runs.c.source_system == source_system)
            .order_by(connector_runs.c.started_at, connector_runs.c.partition_key)
        )
    ).all()


async def test_a_rate_limit_on_day_4_of_7_keeps_days_1_to_3_and_resumes_at_day_4():
    """The plan's case (0.1): a source that answers 429 on the fourth day.
    Days 1-3 stay counted, the cursor moves to day 3, the other job of the
    same source waits for the next run, another source still runs, and the
    next run starts at day 4."""
    calls: list[tuple] = []
    limited = {"on": True}

    async def khmdhs_like(conn, date_from, date_to):
        calls.append((date_from, date_to))
        if limited["on"] and date_from == date(2025, 1, 4):
            raise RateLimitedError(60.0)
        return {"pages_fetched": 1, "records_fetched": 4, "records_upserted": 4}

    other_partition_calls: list[tuple] = []

    async def same_source_other_partition(conn, date_from, date_to):
        other_partition_calls.append((date_from, date_to))
        return {"records_fetched": 1}

    other_source_calls: list[tuple] = []

    async def other_source(conn, date_from, date_to):
        other_source_calls.append((date_from, date_to))
        return {"records_fetched": 1}

    def _job(source, partition, run_window, window_days=7):
        return ScheduledJob(
            source_system=source,
            resource_type="ALL",
            partition_key=partition,
            window_days=window_days,
            backfill_start_date=date(2025, 1, 1),
            min_interval=timedelta(hours=1),
            run_window=run_window,
        )

    limited_job = _job("TEST_SOURCE_LIMITED", "GLOBAL", khmdhs_like)
    sibling_job = _job("TEST_SOURCE_LIMITED", "SECOND", same_source_other_partition)
    other_job = _job("TEST_SOURCE_UNLIMITED", "GLOBAL", other_source, window_days=2)
    now = datetime(2025, 6, 15, tzinfo=timezone.utc)

    engine = create_async_engine(_asyncpg_url())
    try:
        async with engine.connect() as conn:
            for source in ("TEST_SOURCE_LIMITED", "TEST_SOURCE_UNLIMITED"):
                await _cleanup(conn, source)
            try:
                outcomes = await run_due_jobs(conn, [limited_job, sibling_job, other_job], now=now)

                assert calls == [(date(2025, 1, day), date(2025, 1, day)) for day in (1, 2, 3, 4)]
                limited_outcome, sibling_outcome, other_outcome = outcomes
                assert limited_outcome.ran is False
                assert limited_outcome.upstream is True
                assert limited_outcome.kept_to == date(2025, 1, 3)
                assert limited_outcome.stopped_on == date(2025, 1, 4)
                assert limited_outcome.result["records_upserted"] == 12
                assert "rate limited" in limited_outcome.error

                assert sibling_outcome.ran is False
                assert sibling_outcome.skipped_reason.startswith(
                    "left for the next run: TEST_SOURCE_LIMITED refused earlier"
                )
                assert other_partition_calls == []
                assert other_outcome.ran is True
                assert other_source_calls == [
                    (date(2025, 1, 1), date(2025, 1, 1)),
                    (date(2025, 1, 2), date(2025, 1, 2)),
                ]

                cursor_row = await _cursor(conn, "TEST_SOURCE_LIMITED")
                assert cursor_row.cursor_value == {"last_ingested_date": "2025-01-03"}
                assert cursor_row.last_success_at is None  # due again at once
                assert cursor_row.last_error == {
                    "message": "rate limited, retry_after=60.0",
                    "stopped_on": "2025-01-04",
                    "upstream": True,
                }
                runs = await _runs(conn, "TEST_SOURCE_LIMITED")
                assert [(row.partition_key, row.status) for row in runs] == [
                    ("2025-01-01:2025-01-01", "SUCCEEDED"),
                    ("2025-01-02:2025-01-02", "SUCCEEDED"),
                    ("2025-01-03:2025-01-03", "SUCCEEDED"),
                    ("2025-01-04:2025-01-04", "FAILED"),
                ]
                assert runs[-1].error == {"message": "rate limited, retry_after=60.0", "upstream": True}
                # the sibling never started, so it has no cursor row yet
                assert (
                    await conn.execute(
                        select(source_cursors).where(
                            source_cursors.c.source_system == "TEST_SOURCE_LIMITED",
                            source_cursors.c.partition_key == "SECOND",
                        )
                    )
                ).first() is None

                # The next run, once the limit is gone, starts at day 4.
                limited["on"] = False
                calls.clear()
                later = await run_due_jobs(conn, [limited_job], now=now + timedelta(minutes=5))
                assert calls[0] == (date(2025, 1, 4), date(2025, 1, 4))
                assert calls[-1] == (date(2025, 1, 10), date(2025, 1, 10))
                assert later[0].ran is True
                assert later[0].kept_to == date(2025, 1, 10)
                cursor_row = await _cursor(conn, "TEST_SOURCE_LIMITED")
                assert cursor_row.cursor_value == {"last_ingested_date": "2025-01-10"}
                assert cursor_row.last_success_at is not None
                assert cursor_row.last_error is None
            finally:
                for source in ("TEST_SOURCE_LIMITED", "TEST_SOURCE_UNLIMITED"):
                    await _cleanup(conn, source)
    finally:
        await engine.dispose()


async def test_a_rolling_window_behind_since_15_december_keeps_what_it_got():
    """The live case of 31 Dec 2026: the ΚΗΜΔΗΣ cursor stuck at 15 Dec, a
    16-day catch-up window, the source failing on 19 Dec. 16-18 Dec are kept
    and the next run continues from 19 Dec instead of 16 Dec."""
    calls: list[date] = []

    async def failing_on_19th(conn, date_from, date_to):
        calls.append(date_from)
        if date_from == date(2026, 12, 19):
            raise httpx.HTTPStatusError(
                "Server error '502 Bad Gateway'",
                request=httpx.Request("GET", "https://khmdhs.example.test/notices"),
                response=httpx.Response(502),
            )
        return {"records_fetched": 10, "records_upserted": 10}

    job = ScheduledJob(
        source_system="TEST_SOURCE_ROLLING",
        resource_type="ALL",
        partition_key="GLOBAL",
        window_days=30,
        backfill_start_date=date(2024, 1, 1),
        min_interval=timedelta(hours=23),
        run_window=failing_on_19th,
        rolling_lookback_days=3,
    )
    engine = create_async_engine(_asyncpg_url())
    try:
        async with engine.connect() as conn:
            await _cleanup(conn, job.source_system)
            try:
                await conn.execute(
                    source_cursors.insert().values(
                        source_system=job.source_system,
                        resource_type="ALL",
                        partition_key="GLOBAL",
                        cursor_value={"last_ingested_date": "2026-12-15"},
                        last_success_at=datetime(2026, 8, 13, tzinfo=timezone.utc),
                    )
                )
                await conn.commit()
                now = datetime(2026, 12, 31, 2, 30, tzinfo=timezone.utc)
                outcome = (await run_due_jobs(conn, [job], now=now))[0]
                assert outcome.date_from == date(2026, 12, 16)
                assert outcome.date_to == date(2026, 12, 31)
                assert calls == [date(2026, 12, day) for day in (16, 17, 18, 19)]
                assert outcome.kept_to == date(2026, 12, 18)
                assert outcome.upstream is True
                cursor_row = await _cursor(conn, job.source_system)
                assert cursor_row.cursor_value == {"last_ingested_date": "2026-12-18"}

                calls.clear()
                await run_due_jobs(conn, [job], now=now + timedelta(hours=1))
                assert calls[0] == date(2026, 12, 19)
            finally:
                await _cleanup(conn, job.source_system)
    finally:
        await engine.dispose()


async def test_runs_left_running_by_a_stopped_program_are_closed():
    source = "TEST_SOURCE_INTERRUPTED"
    engine = create_async_engine(_asyncpg_url())
    try:
        async with engine.connect() as conn:
            await _cleanup(conn, source)
            try:
                old_scheduled, recent_scheduled, old_manual = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
                for run_id, hours_ago, triggered_by in (
                    (old_scheduled, 13, "SCHEDULE"),
                    (recent_scheduled, 1, "SCHEDULE"),
                    (old_manual, 13, "MANUAL"),
                ):
                    await conn.execute(
                        connector_runs.insert().values(
                            id=run_id,
                            source_system=source,
                            resource_type="ALL",
                            partition_key=f"{hours_ago}:{triggered_by}",
                            run_type="INCREMENTAL",
                            status="RUNNING",
                            triggered_by=triggered_by,
                            started_at=sa.func.now() - timedelta(hours=hours_ago),
                        )
                    )
                await conn.commit()

                await run_due_jobs(conn, [], now=datetime.now(timezone.utc))

                statuses = {
                    row.id: (row.status, row.error, row.finished_at is not None)
                    for row in await _runs(conn, source)
                }
                assert statuses[old_scheduled][0] == "FAILED"
                assert statuses[old_scheduled][1]["message"].startswith("interrupted")
                assert statuses[old_scheduled][2] is True
                assert statuses[recent_scheduled][0] == "RUNNING"
                assert statuses[old_manual][0] == "RUNNING"
            finally:
                await _cleanup(conn, source)
    finally:
        await engine.dispose()
