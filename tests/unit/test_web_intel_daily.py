"""The daily web-intel step: budgets, isolation of each part, ΓΕΜΗ key gate."""

from __future__ import annotations

from collections import Counter

import pytest

from services.web_intel import daily
from services.web_intel.daily import DailyWebIntelBudgets, run_daily_web_intel


class _Fetcher:
    closed = False

    async def aclose(self) -> None:
        self.closed = True


def test_budgets_default_and_from_env():
    assert DailyWebIntelBudgets.from_env({}) == DailyWebIntelBudgets()
    budgets = DailyWebIntelBudgets.from_env({
        "DAILY_WEB_INTEL_WEBSITES": "0", "DAILY_WEB_INTEL_MEDIA_SEARCH": "5",
        "DAILY_WEB_INTEL_FILINGS": "7", "DAILY_WEB_INTEL_FEEDS": "false",
    })
    assert budgets == DailyWebIntelBudgets(websites=0, media_search=5, filings=7, feeds=False)
    with pytest.raises(ValueError):
        DailyWebIntelBudgets.from_env({"DAILY_WEB_INTEL_WEBSITES": "-1"})


def test_compose_defaults_match_the_code():
    from pathlib import Path

    compose = (Path(__file__).parents[2] / "infra/docker/docker-compose.yml").read_text()
    defaults = DailyWebIntelBudgets()
    assert f"DAILY_WEB_INTEL_WEBSITES:-{defaults.websites}}}" in compose
    assert f"DAILY_WEB_INTEL_MEDIA_SEARCH:-{defaults.media_search}}}" in compose
    assert f"DAILY_WEB_INTEL_FILINGS:-{defaults.filings}}}" in compose


async def test_a_failing_part_does_not_stop_the_others(monkeypatch):
    calls: list[tuple[str, int | None]] = []

    async def feeds(engine, fetcher, args):
        calls.append(("feeds", None))
        raise OSError("publisher down")

    async def websites(engine, fetcher, args):
        calls.append(("websites", args.limit))
        return Counter(OK=3, facts=12)

    async def media_search(engine, fetcher, args):
        calls.append(("media-search", args.limit))
        return Counter(searches=4)

    async def filings(engine, args):
        calls.append(("filings", args.limit))
        return Counter(companies=2)

    monkeypatch.setattr(daily.cli, "run_feeds", feeds)
    monkeypatch.setattr(daily.cli, "run_websites", websites)
    monkeypatch.setattr(daily.cli, "run_media_search", media_search)
    async def financials(engine, args):
        calls.append(("financials", args.refresh_when_due))
        return Counter(statements_read=1)

    monkeypatch.setattr(daily.cli, "run_filings", filings)
    monkeypatch.setattr(daily.cli, "run_financials", financials)
    monkeypatch.setenv("GEMI_API_KEY", "test-key")
    fetcher, lines = _Fetcher(), []

    results = await run_daily_web_intel(
        object(), DailyWebIntelBudgets(websites=10, media_search=3, filings=2), fetcher=fetcher, log=lines.append,
    )

    assert calls == [("feeds", None), ("websites", 10), ("media-search", 3), ("filings", 2), ("financials", True)]
    assert results["feeds"] == "FAILED -> OSError: publisher down"
    assert results["websites"] == Counter(OK=3, facts=12)
    assert results["filings"] == Counter(companies=2)
    assert results["financials"] == Counter(statements_read=1)
    assert "web intel websites: OK=3, facts=12" in lines
    assert not fetcher.closed  # a fetcher passed in belongs to the caller


async def test_zero_budget_skips_a_part_and_filings_need_the_gemi_key(monkeypatch):
    called: list[str] = []

    async def record(name):
        called.append(name)
        return Counter()

    monkeypatch.setattr(daily.cli, "run_feeds", lambda *a: record("feeds"))
    monkeypatch.setattr(daily.cli, "run_websites", lambda *a: record("websites"))
    monkeypatch.setattr(daily.cli, "run_media_search", lambda *a: record("media-search"))
    monkeypatch.setattr(daily.cli, "run_filings", lambda *a: record("filings"))
    monkeypatch.setattr(daily.cli, "run_financials", lambda *a: record("financials"))
    monkeypatch.delenv("GEMI_API_KEY", raising=False)

    results = await run_daily_web_intel(
        object(), DailyWebIntelBudgets(websites=0, media_search=0, filings=5, feeds=True),
        fetcher=_Fetcher(), log=lambda _: None,
    )

    assert called == ["feeds"]
    assert results["filings"] == "inactive -> GEMI_API_KEY is not set"
    assert results["financials"] == "inactive -> GEMI_API_KEY is not set"
    assert set(results) == {"feeds", "filings", "financials"}


@pytest.mark.parametrize(("argv", "expected"), [
    (["run-once"], True),
    (["run-once", "--no-web-intel"], False),
    (["run-daily"], True),
    (["run-daily", "--no-web-intel"], False),
])
def test_daily_cycle_runs_web_intel_unless_switched_off(monkeypatch, argv, expected):
    from services.ingestion.orchestration import cli as orchestration

    seen: dict[str, object] = {}

    async def fake_once(*args, **kwargs):
        seen["with_web_intel"] = kwargs.get("with_web_intel")
        seen["with_recalibration"] = kwargs.get("with_recalibration")

    async def fake_daily(*args, **kwargs):
        seen["with_web_intel"] = args[-1]
        seen["with_recalibration"] = kwargs.get("with_recalibration")

    monkeypatch.setattr(orchestration, "_run_once", fake_once)
    monkeypatch.setattr(orchestration, "_run_daily", fake_daily)
    monkeypatch.setattr("sys.argv", ["cli", *argv, "--database-url", "postgresql://test/test"])
    orchestration.main()
    assert seen["with_web_intel"] is expected


@pytest.mark.parametrize(("argv", "expected"), [
    (["run-once"], True),
    (["run-once", "--no-recalibration"], False),
    (["run-daily"], True),
    (["run-daily", "--no-recalibration"], False),
])
def test_daily_cycle_measures_the_figures_again_unless_switched_off(monkeypatch, argv, expected):
    from services.ingestion.orchestration import cli as orchestration

    seen: dict[str, object] = {}

    async def fake_once(*args, **kwargs):
        seen["with_recalibration"] = kwargs.get("with_recalibration")

    async def fake_daily(*args, **kwargs):
        seen["with_recalibration"] = kwargs.get("with_recalibration")

    monkeypatch.setattr(orchestration, "_run_once", fake_once)
    monkeypatch.setattr(orchestration, "_run_daily", fake_daily)
    monkeypatch.setattr("sys.argv", ["cli", *argv, "--database-url", "postgresql://test/test"])
    orchestration.main()
    assert seen["with_recalibration"] is expected
