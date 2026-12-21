"""Web intelligence as one step of the daily cycle.

Runs after the analytics marts, because the companies to look at are the
winners in `process_rollups`. Each part is capped and isolated: a publisher
that is down or ΓΕΜΗ without an API key only skips that part.

* feeds: every publisher feed, every day (new articles only);
* websites: the next `websites` winners whose site was not read in 30 days;
* media search: the next `media_search` winners not searched in 30 days;
* filings: the next `filings` winners with no ΓΕΜΗ filings stored
  (needs GEMI_API_KEY; ΓΕΜΗ allows 8 requests a minute);
* financials: turnover and profit of the workspaces' own companies from
  their latest filed statements, read once each (the bid margin comes from
  them); their filings are listed again while last year's statement is
  missing, so a newly filed one is read within a day (needs GEMI_API_KEY).

Budgets come from DAILY_WEB_INTEL_WEBSITES, DAILY_WEB_INTEL_MEDIA_SEARCH and
DAILY_WEB_INTEL_FILINGS; 0 switches a part off. DAILY_WEB_INTEL_FINANCIALS=false
switches the financials off.
"""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncEngine

from . import cli
from .fetch import PoliteFetcher


@dataclass(frozen=True)
class DailyWebIntelBudgets:
    websites: int = 40
    media_search: int = 15
    filings: int = 40
    feeds: bool = True
    financials: bool = True

    @classmethod
    def from_env(cls, environ: Mapping[str, str] = os.environ) -> "DailyWebIntelBudgets":
        def number(name: str, default: int) -> int:
            value = int(environ.get(name, str(default)))
            if value < 0:
                raise ValueError(f"{name} must not be negative")
            return value

        return cls(
            websites=number("DAILY_WEB_INTEL_WEBSITES", cls.websites),
            media_search=number("DAILY_WEB_INTEL_MEDIA_SEARCH", cls.media_search),
            filings=number("DAILY_WEB_INTEL_FILINGS", cls.filings),
            feeds=environ.get("DAILY_WEB_INTEL_FEEDS", "true").lower() not in {"0", "false", "no"},
            financials=environ.get("DAILY_WEB_INTEL_FINANCIALS", "true").lower() not in {"0", "false", "no"},
        )


async def run_daily_web_intel(
    engine: AsyncEngine,
    budgets: DailyWebIntelBudgets,
    *,
    fetcher: PoliteFetcher | None = None,
    log: Callable[[str], None] = print,
) -> dict[str, Counter[str] | str]:
    """Run each enabled part; returns its totals, or the error that stopped it."""
    parser = cli.build_parser()
    parts: list[tuple[str, list[str]]] = []
    if budgets.feeds:
        parts.append(("feeds", ["feeds"]))
    if budgets.websites:
        parts.append(("websites", ["websites", "--limit", str(budgets.websites)]))
    if budgets.media_search:
        parts.append(("media-search", ["media-search", "--limit", str(budgets.media_search)]))

    results: dict[str, Counter[str] | str] = {}
    own_fetcher = fetcher is None
    fetcher = fetcher or PoliteFetcher()
    try:
        for name, argv in parts:
            args = parser.parse_args(argv)
            runner: Callable[..., Awaitable[Counter[str]]] = {
                "feeds": cli.run_feeds, "websites": cli.run_websites, "media-search": cli.run_media_search,
            }[name]
            try:
                results[name] = await runner(engine, fetcher, args)
            except Exception as exc:  # noqa: BLE001 - one part must not stop the others
                results[name] = f"FAILED -> {type(exc).__name__}: {exc}"
            log(f"web intel {name}: {_describe(results[name])}")
    finally:
        if own_fetcher:
            await fetcher.aclose()

    if budgets.filings:
        if not os.environ.get("GEMI_API_KEY"):
            results["filings"] = "inactive -> GEMI_API_KEY is not set"
        else:
            try:
                results["filings"] = await cli.run_filings(
                    engine, parser.parse_args(["filings", "--limit", str(budgets.filings)]))
            except Exception as exc:  # noqa: BLE001
                results["filings"] = f"FAILED -> {type(exc).__name__}: {exc}"
        log(f"web intel filings: {_describe(results['filings'])}")

    if budgets.financials:
        if not os.environ.get("GEMI_API_KEY"):
            results["financials"] = "inactive -> GEMI_API_KEY is not set"
        else:
            try:
                results["financials"] = await cli.run_financials(
                    engine, parser.parse_args(["financials", "--refresh-when-due"]))
            except Exception as exc:  # noqa: BLE001
                results["financials"] = f"FAILED -> {type(exc).__name__}: {exc}"
        log(f"web intel financials: {_describe(results['financials'])}")
    return results


def _describe(result: Counter[str] | str) -> str:
    if isinstance(result, str):
        return result
    return ", ".join(f"{key}={value}" for key, value in sorted(result.items())) or "nothing to do"
