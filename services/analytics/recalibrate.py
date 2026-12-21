"""Measure the figures the answers rely on again, on a period that moves with the data.

The nightly cycle runs this after the marts (it reads process_rollups). Each
measurement runs when its last one is older than its interval:

    payment_record   weekly   every buyer's contracts since July 2025 and the
                              payments since January 2026, as of today
    direct_award     weekly   requests published in the 90 days that end
                              FOLLOW_DAYS before the last award loaded
    repeat_purchase  weekly   requests in the 45 days that end FOLLOW_DAYS
                              before the last award, a year or more after
                              the history starts
    coming_up        weekly   contracts signed in the 137 days that end 395
                              days before the last award
    odds             monthly  up to 2,500 tenders and 2,500 direct awards from
                              the last six months, each with a year or more
                              of history before it

Periods are computed from the loaded data: the last award and the first month
of the unbroken run of well-covered months before it. A measurement whose
sample is less than half the last one's is not stored (a gap in the data, not
a change in the market) and the last one stays in use.

    python -m services.analytics.recalibrate            # the due ones
    python -m services.analytics.recalibrate --force    # all of them now
    python -m services.analytics.recalibrate --only odds --force
"""

from __future__ import annotations

import argparse
import asyncio
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from services.analytics import calibrations
from services.analytics.bid_signals import COMPETITIVE_GROUP, DIRECT_GROUP, covered_months_before, months_back
from services.analytics.direct_award import FOLLOW_DAYS
from services.analytics.payment_record import CONTRACTS_FROM
from services.analytics.coming_up import WINDOWS

EVERY_DAYS: dict[str, int] = {
    "payment_record": 7,
    "direct_award": 7,
    "repeat_purchase": 7,
    "coming_up": 7,
    "odds": 28,
}
# Days are counted on the calendar where the nightly cycle runs: a measurement
# made on the 20th, at night or by hand in the evening, is due again on the
# night of the 27th.
TIMEZONE = ZoneInfo("Europe/Athens")

DIRECT_DAYS = 90
DIRECT_HISTORY_DAYS = 180       # before the first request, to tell new suppliers from known ones
REPEAT_DAYS = 45
REPEAT_HISTORY_DAYS = 365       # a yearly renewal must find last year's contract
COMING_UP_DAYS = 137
ODDS_DAYS = 183
ODDS_HISTORY_MONTHS = 12
ODDS_LIMIT = 2500                # per procedures group; half sets the bands, half checks them
MIN_DAYS = {"direct_award": 30, "repeat_purchase": 14, "coming_up": 30, "odds": 30}
MIN_SAMPLE_SHARE = 0.5


@dataclass(frozen=True)
class Period:
    since: date
    until: date
    history_from: date


@dataclass(frozen=True)
class Loaded:
    last_award: date
    history_from: date


def add_months(day: date, months: int) -> date:
    return months_back(day, -months)


def periods(loaded: Loaded, today: date) -> dict[str, Period | str]:
    """The period each measurement looks at, or why it cannot run yet."""
    end, start = loaded.last_award, loaded.history_from
    found: dict[str, Period | str] = {
        "payment_record": Period(CONTRACTS_FROM, today, CONTRACTS_FROM),
    }
    until = end - timedelta(days=FOLLOW_DAYS)
    found["direct_award"] = Period(
        max(start + timedelta(days=DIRECT_HISTORY_DAYS), until - timedelta(days=DIRECT_DAYS)), until, start)
    found["repeat_purchase"] = Period(
        max(start + timedelta(days=REPEAT_HISTORY_DAYS), until - timedelta(days=REPEAT_DAYS)), until, start)
    until = end - timedelta(days=WINDOWS["year"][1])
    found["coming_up"] = Period(max(start, until - timedelta(days=COMING_UP_DAYS)), until, start)
    found["odds"] = Period(max(add_months(start, ODDS_HISTORY_MONTHS), end - timedelta(days=ODDS_DAYS)), end, start)
    for name, minimum in MIN_DAYS.items():
        period = found[name]
        if isinstance(period, Period) and (period.until - period.since).days < minimum:
            found[name] = (f"not enough history: needs {minimum} days in "
                           f"{period.since.isoformat()}..{period.until.isoformat()}")
    return found


def next_due(name: str, last: datetime | None) -> date | None:
    """The day of the nightly run that measures again."""
    return last.astimezone(TIMEZONE).date() + timedelta(days=EVERY_DAYS[name]) if last else None


def is_due(name: str, last: datetime | None, now: datetime) -> bool:
    return last is None or now.astimezone(TIMEZONE).date() >= next_due(name, last)


def sample_size(name: str, data: dict[str, Any] | None) -> int:
    """How many cases a measurement rests on; for the odds, per procedures
    group the full-history entry's tenders, added up."""
    if not data:
        return 0
    if name == "payment_record":
        return int((data.get("record") or {}).get("contracts") or 0)
    if name == "coming_up":
        return sum(int(group.get("contracts") or 0) for group in (data.get("kinds") or {}).values())
    if name == "direct_award":
        return sum(int(band.get("requests") or 0) for band in (data.get("bands") or {}).values())
    if name == "repeat_purchase":
        return int((data.get("overall") or {}).get("direct_awards") or 0)
    if name == "odds":
        entries = data.get("entries") or ()
        full = [entry for entry in entries if entry.get("min_history_months", 0) >= ODDS_HISTORY_MONTHS]
        return sum(entry_tenders(entry) for entry in full or entries)
    raise ValueError(name)


def entry_tenders(entry: dict[str, Any]) -> int:
    return int(entry.get("tenders") or sum(band.get("tenders", 0) + (band.get("check_tenders") or 0)
                                           for band in entry.get("bands") or ()))


def too_small(new: int, previous: int) -> bool:
    return previous > 0 and new < MIN_SAMPLE_SHARE * previous


_LOADED = sa.text(
    """
    SELECT date_trunc('month', COALESCE(first_award_on, first_contract_on))::date AS month,
           count(*) AS awards, max(COALESCE(first_award_on, first_contract_on)) AS last_day
    FROM process_rollups
    WHERE supplier_count > 0 AND COALESCE(first_award_on, first_contract_on) <= :today
    GROUP BY 1
    """
)


async def loaded_history(conn: AsyncConnection, today: date) -> Loaded | None:
    rows = (await conn.execute(_LOADED, {"today": today})).all()
    if not rows:
        return None
    last_award = max(row.last_day for row in rows)
    months = covered_months_before(last_award, {row.month: row.awards for row in rows})
    return Loaded(last_award=last_award, history_from=months_back(last_award, months))


async def _read_only(conn: AsyncConnection) -> None:
    await conn.execute(sa.text("SET TRANSACTION READ ONLY"))


async def _measure(engine: AsyncEngine, name: str, period: Period, today: date,
                   fresh: dict[str, dict[str, Any]], log: Callable[[str], None]) -> dict[str, Any] | None:
    if name == "odds":
        return await _measure_odds(engine, period, log)
    async with engine.connect() as conn:
        await _read_only(conn)
        if name == "payment_record":
            from services.analytics.payment_record import measure_country
            return await measure_country(conn, today=today, log_progress=log)
        if name == "coming_up":
            from services.analytics.backtests import coming_up
            return await coming_up.calibration(conn, period.since, period.until)
        if name == "direct_award":
            from services.analytics.backtests import direct_award
            return await direct_award.calibration(conn, period.since, period.until, period.history_from)
        if name == "repeat_purchase":
            from services.analytics.backtests import repeat_purchase
            return await repeat_purchase.calibration(
                conn, period.since, period.until, period.history_from,
                direct=fresh.get("direct_award") or calibrations.current("direct_award"),
            )
    raise ValueError(name)


async def _measure_odds(engine: AsyncEngine, period: Period, log: Callable[[str], None]) -> dict[str, Any] | None:
    """The odds with each procedures group measured again; None when neither
    could be (the last measurement stays, and no new one is recorded)."""
    from services.analytics.backtests import odds as backtest

    entries = list((calibrations.current("odds") or {}).get("entries") or ())
    renewed = 0
    measured = backtest.read_only_engine(engine.url)
    try:
        for procedures in (COMPETITIVE_GROUP, DIRECT_GROUP):
            sample = backtest.Sample(since=period.since, until=period.until, procedures=procedures, limit=ODDS_LIMIT)
            try:
                entry = backtest.calibration_entry(await backtest.collect(measured, sample, log=log), sample)
            except backtest.NotEnoughHistory as exc:
                log(f"recalibration odds {procedures}: kept the last one -> {exc}")
                continue
            previous = sum(entry_tenders(e) for e in entries
                           if e["procedures"] == procedures and e["min_history_months"] >= ODDS_HISTORY_MONTHS)
            if too_small(entry_tenders(entry), min(previous, ODDS_LIMIT)):
                log(f"recalibration odds {procedures}: kept the last one -> sample {entry_tenders(entry)} "
                    f"is under half the last one's ({previous})")
                continue
            entries = backtest.merge_entries(entries, entry)
            renewed += 1
    finally:
        await measured.dispose()
    return {"entries": entries} if renewed else None


async def recalibrate_due(
    engine: AsyncEngine, *, today: date | None = None, force: bool = False,
    only: tuple[str, ...] | None = None, log: Callable[[str], None] = print,
) -> dict[str, str]:
    """Measure the due figures again and store them; one failing does not stop
    the others. Returns what happened to each."""
    today = today or date.today()
    now = datetime.now(timezone.utc)
    outcome: dict[str, str] = {}
    async with engine.connect() as conn:
        await calibrations.refresh_if_stale(conn, max_age=0)
        loaded = await loaded_history(conn, today)
        last = {name: await calibrations.last_run(conn, name) for name in calibrations.NAMES}
    if loaded is None:
        return {name: "skipped -> no awards loaded" for name in calibrations.NAMES}
    planned = periods(loaded, today)
    fresh: dict[str, dict[str, Any]] = {}
    # direct_award before repeat_purchase: the repeats are counted in its bands.
    for name in ("payment_record", "direct_award", "repeat_purchase", "coming_up", "odds"):
        if only and name not in only:
            continue
        period = planned[name]
        if isinstance(period, str):
            outcome[name] = f"skipped -> {period}"
        elif not force and not is_due(name, last[name], now):
            outcome[name] = f"not due (last {last[name]:%Y-%m-%d})"
        else:
            try:
                data = await _measure(engine, name, period, today, fresh, log)
                previous = sample_size(name, calibrations.current(name))
                size = sample_size(name, data)
                if data is None:
                    outcome[name] = "kept the last one -> nothing could be measured again"
                elif name != "odds" and too_small(size, previous):
                    outcome[name] = f"kept the last one -> sample {size} is under half the last one's ({previous})"
                else:
                    async with engine.begin() as conn:
                        await calibrations.save(conn, name, data, period_from=period.since, period_to=period.until)
                    fresh[name] = data
                    outcome[name] = f"stored ({period.since}..{period.until}, sample {size})"
            except Exception as exc:  # noqa: BLE001 - the others still run
                outcome[name] = f"FAILED -> {type(exc).__name__}: {exc}"
        log(f"recalibration {name}: {outcome[name]}")
    return outcome


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--force", action="store_true", help="measure even when not due")
    parser.add_argument("--only", action="append", choices=calibrations.NAMES)
    parser.add_argument("--today", type=date.fromisoformat)
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url or $DATABASE_URL is required")

    async def run() -> None:
        engine = create_async_engine(args.database_url.replace("postgresql://", "postgresql+asyncpg://", 1))
        try:
            await recalibrate_due(engine, today=args.today, force=args.force,
                                  only=tuple(args.only) if args.only else None)
        finally:
            await engine.dispose()

    asyncio.run(run())


if __name__ == "__main__":
    main()
