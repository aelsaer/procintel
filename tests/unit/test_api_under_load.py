"""The API under a busy database: slow risk indicators are cut off one by one,
start-up does not wait for the coverage summary, and the pool is larger."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest

from services.analytics import risk_indicators

INDICATORS = (
    "high_buyer_concentration", "repeat_same_contractor", "few_distinct_suppliers", "repeated_modifications",
    "large_value_increase", "unusual_award_to_contract_delay", "company_inactive_in_later_snapshot",
    "short_submission_deadline", "historical_benchmark_deviation", "awards_near_threshold",
    "procurement_fragmentation", "missing_expected_linked_acts",
)


def fake_conn() -> MagicMock:
    conn = MagicMock()
    conn.execute = AsyncMock()
    conn.savepoints = []

    async def begin_nested():
        savepoint = MagicMock(rollback=AsyncMock(), commit=AsyncMock())
        conn.savepoints.append(savepoint)
        return savepoint

    conn.begin_nested = begin_nested
    return conn


@pytest.mark.asyncio
async def test_a_slow_risk_indicator_is_left_out_and_the_others_are_returned(monkeypatch) -> None:
    for name in INDICATORS:
        monkeypatch.setattr(risk_indicators, name, AsyncMock(return_value=[name]))

    async def too_slow(conn, *, limit):
        raise RuntimeError("canceling statement due to statement timeout")

    monkeypatch.setattr(risk_indicators, "historical_benchmark_deviation", too_slow)
    conn = fake_conn()

    found = await risk_indicators.compute_risk_indicators(conn, limit_per_indicator=5, seconds_per_indicator=30)

    assert "historical_benchmark_deviation" not in found
    assert len(found) == len(INDICATORS) - 1
    statement, params = conn.execute.await_args.args
    assert "statement_timeout" in str(statement) and params == {"ms": "30000"}
    rolled_back = [index for index, savepoint in enumerate(conn.savepoints) if savepoint.rollback.await_count]
    assert rolled_back == [INDICATORS.index("historical_benchmark_deviation")]


@pytest.mark.asyncio
async def test_without_a_time_limit_a_failure_still_fails_the_call(monkeypatch) -> None:
    for name in INDICATORS:
        monkeypatch.setattr(risk_indicators, name, AsyncMock(return_value=[]))
    monkeypatch.setattr(risk_indicators, "procurement_fragmentation", AsyncMock(side_effect=RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        await risk_indicators.compute_risk_indicators(fake_conn())


@pytest.mark.asyncio
async def test_the_api_starts_without_waiting_for_the_coverage_summary(monkeypatch) -> None:
    from apps.api import main

    started, release = asyncio.Event(), asyncio.Event()

    async def slow_summary(conn):
        started.set()
        await release.wait()

    @asynccontextmanager
    async def connect():
        yield object()

    monkeypatch.setenv("DATABASE_URL", "postgresql://example/test")
    monkeypatch.setattr(main.analytics, "data_coverage", slow_summary)
    monkeypatch.setattr(main, "get_engine", lambda: MagicMock(connect=connect))

    async with main.lifespan(main.app):
        await asyncio.wait_for(started.wait(), timeout=1)
        assert not release.is_set()  # serving while the summary is still being built
    # Shutting down cancels the unfinished warm-up instead of waiting for it.


@pytest.mark.asyncio
async def test_the_api_pool_is_larger_and_configurable(monkeypatch) -> None:
    from apps.api import db

    monkeypatch.setattr(db, "_engines", {})
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:secret@localhost:5432/procintel_test")
    monkeypatch.delenv("PROCINTEL_DB_POOL_SIZE", raising=False)
    engine = db.get_engine()
    assert (engine.pool.size(), engine.pool._max_overflow) == (10, 20)
    await engine.dispose()

    monkeypatch.setattr(db, "_engines", {})
    monkeypatch.setenv("PROCINTEL_DB_POOL_SIZE", "4")
    engine = db.get_engine()
    assert engine.pool.size() == 4
    await engine.dispose()
