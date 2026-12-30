"""Pure date-window computation (`scheduler.compute_window`) — the logic
`run_due_jobs` uses to decide whether a job is due and, if so, which
window to run. Split out precisely so this is testable without a
database; `run_due_jobs` itself (locking, cursor writes, connector_runs
rows) needs a real Postgres instance — see
tests/integration/test_orchestration_scheduler_db.py.
"""

from datetime import date, datetime, timedelta, timezone

from services.ingestion.orchestration.scheduler import ScheduledJob, compute_window

NOW = datetime(2025, 6, 15, 12, 0, tzinfo=timezone.utc)


def _job(**overrides) -> ScheduledJob:
    defaults = dict(
        source_system="KHMDHS",
        resource_type="ALL",
        partition_key="GLOBAL",
        window_days=30,
        backfill_start_date=date(2024, 1, 1),
        min_interval=timedelta(hours=1),
        run_window=None,
    )
    defaults.update(overrides)
    return ScheduledJob(**defaults)


def test_no_cursor_yet_starts_from_backfill_start_date():
    job = _job()
    window = compute_window(cursor_value=None, last_success_at=None, job=job, now=NOW)
    assert window == (date(2024, 1, 1), date(2024, 1, 30))  # 30-day window from backfill_start_date


def test_window_is_capped_at_today():
    job = _job(backfill_start_date=date(2025, 6, 1), window_days=30)
    window = compute_window(cursor_value=None, last_success_at=None, job=job, now=NOW)
    assert window == (date(2025, 6, 1), date(2025, 6, 15))  # capped at NOW's date, not the full 30 days


def test_resumes_from_the_day_after_the_last_ingested_date():
    job = _job(window_days=30)
    window = compute_window(
        cursor_value={"last_ingested_date": "2025-05-01"},
        last_success_at=NOW - timedelta(days=2),
        job=job,
        now=NOW,
    )
    assert window == (date(2025, 5, 2), date(2025, 5, 31))


def test_not_due_within_min_interval_of_last_success():
    job = _job(min_interval=timedelta(hours=1))
    window = compute_window(
        cursor_value={"last_ingested_date": "2025-06-14"},
        last_success_at=NOW - timedelta(minutes=30),
        job=job,
        now=NOW,
    )
    assert window is None


def test_due_once_min_interval_has_elapsed():
    job = _job(min_interval=timedelta(hours=1))
    window = compute_window(
        cursor_value={"last_ingested_date": "2025-06-14"},
        last_success_at=NOW - timedelta(hours=2),
        job=job,
        now=NOW,
    )
    assert window == (date(2025, 6, 15), date(2025, 6, 15))


def test_already_caught_up_to_today_returns_none():
    job = _job(min_interval=timedelta(seconds=0))
    window = compute_window(
        cursor_value={"last_ingested_date": "2025-06-15"},
        last_success_at=NOW - timedelta(days=1),
        job=job,
        now=NOW,
    )
    assert window is None


def test_rolling_job_starts_with_recent_overlap_instead_of_historical_backfill():
    job = _job(min_interval=timedelta(hours=23), rolling_lookback_days=3)

    window = compute_window(cursor_value=None, last_success_at=None, job=job, now=NOW)

    assert window == (date(2025, 6, 13), date(2025, 6, 15))


def test_rolling_job_catches_up_missed_window_before_recent_overlap():
    job = _job(min_interval=timedelta(hours=23), rolling_lookback_days=3)

    window = compute_window(
        cursor_value={"last_ingested_date": "2025-05-01"},
        last_success_at=NOW - timedelta(hours=24),
        job=job,
        now=NOW,
    )

    assert window == (date(2025, 5, 2), date(2025, 5, 31))


def test_rolling_job_recovers_short_outage_without_skipping_days():
    job = _job(min_interval=timedelta(hours=23), rolling_lookback_days=3)

    window = compute_window(
        cursor_value={"last_ingested_date": "2025-06-08"},
        last_success_at=NOW - timedelta(days=7),
        job=job,
        now=NOW,
    )

    assert window == (date(2025, 6, 9), date(2025, 6, 15))


def test_a_cursor_moved_by_kept_days_is_resumed_before_any_window_finished():
    """Days are kept one by one, so the cursor can move while
    last_success_at is still empty: the next run starts after it, not again
    at the backfill start."""
    job = _job(window_days=7)
    window = compute_window(
        cursor_value={"last_ingested_date": "2024-01-03"},
        last_success_at=None,
        job=job,
        now=NOW,
    )
    assert window == (date(2024, 1, 4), date(2024, 1, 10))


def test_chunk_days_must_be_positive():
    import pytest

    with pytest.raises(ValueError, match="chunk_days"):
        compute_window(cursor_value=None, last_success_at=None, job=_job(chunk_days=0), now=NOW)


def test_source_refusals_are_told_apart_from_our_own_failures():
    import httpx

    from packages.source_clients.retry import CircuitOpenError, RateLimitedError, TransientServerError
    from services.ingestion.orchestration.scheduler import is_upstream_error

    request = httpx.Request("GET", "https://source.example.test")
    assert is_upstream_error(RateLimitedError(30.0))
    assert is_upstream_error(TransientServerError("HTTP 502"))
    assert is_upstream_error(CircuitOpenError("open", retry_after=60))
    assert is_upstream_error(httpx.ConnectError("refused", request=request))
    assert is_upstream_error(httpx.ReadTimeout("slow", request=request))
    assert is_upstream_error(
        httpx.HTTPStatusError("503", request=request, response=httpx.Response(503, request=request))
    )
    assert is_upstream_error(
        httpx.HTTPStatusError("429", request=request, response=httpx.Response(429, request=request))
    )
    assert not is_upstream_error(
        httpx.HTTPStatusError("404", request=request, response=httpx.Response(404, request=request))
    )
    assert not is_upstream_error(ValueError("bad date"))
    assert not is_upstream_error(RuntimeError("upstream API exploded"))

    # Wrapped by a connector: still the source's refusal.
    try:
        try:
            raise RateLimitedError(None)
        except RateLimitedError as inner:
            raise RuntimeError("resource notice failed") from inner
    except RuntimeError as wrapped:
        assert is_upstream_error(wrapped)


def test_per_day_results_add_up_to_the_window_total():
    from services.ingestion.orchestration.scheduler import _merge_results

    total: dict = {}
    _merge_results(
        total,
        {
            "records_upserted": 3,
            "enrichment_succeeded": {"GEMI": 2},
            "record_failures": [{"adam": f"A{i}"} for i in range(8)],
        },
    )
    _merge_results(
        total,
        {
            "records_upserted": 4,
            "enrichment_succeeded": {"GEMI": 1, "MEF": 5},
            "record_failures": [{"adam": f"B{i}"} for i in range(8)],
        },
    )
    assert total["records_upserted"] == 7
    assert total["enrichment_succeeded"] == {"GEMI": 3, "MEF": 5}
    assert len(total["record_failures"]) == 10  # the first ten are kept


def test_a_stopped_window_is_reported_with_what_was_kept():
    from services.ingestion.orchestration.cli import _stopped_text
    from services.ingestion.orchestration.scheduler import JobRunOutcome

    outcome = JobRunOutcome(
        job=_job(),
        ran=False,
        date_from=date(2026, 12, 16),
        date_to=date(2026, 12, 31),
        error="rate limited, retry_after=60.0",
        kept_to=date(2026, 12, 18),
        stopped_on=date(2026, 12, 19),
        upstream=True,
    )
    assert _stopped_text(outcome) == (
        "kept 2026-12-16..2026-12-18 of 2026-12-16..2026-12-31; "
        "stopped on 2026-12-19 (the source refused): rate limited, retry_after=60.0"
    )
    nothing = JobRunOutcome(
        job=_job(),
        ran=False,
        date_from=date(2026, 12, 16),
        date_to=date(2026, 12, 31),
        error="boom",
        stopped_on=date(2026, 12, 16),
    )
    assert _stopped_text(nothing).startswith("nothing kept of 2026-12-16..2026-12-31; stopped on 2026-12-16 (failed)")
