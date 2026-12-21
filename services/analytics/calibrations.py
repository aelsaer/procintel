"""The measured figures the answers rely on, and where they are kept.

Five sets of figures are measured on the loaded history, not typed in:

    odds             how often a company new to the buyer won, by score band
    coming_up        how often a contract was signed again a year later
    direct_award     what followed a request for funds, by amount band
    repeat_purchase  who got a repeat purchase, by CPV division
    payment_record   the country's payment and contract record

The nightly cycle measures each again on a period that moves with the data
(services/analytics/recalibrate.py) and stores it in `analytics_calibrations`
with its period and date. Every process (API, workers, scheduler) reads the
latest stored row, checking for a newer one every few minutes. The JSON file
shipped next to each module is used only until the first measurement is
stored, so a new installation still answers.
"""

from __future__ import annotations

import json
import logging
import math
import time
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

logger = logging.getLogger(__name__)

NAMES = ("odds", "coming_up", "direct_award", "repeat_purchase", "payment_record")
_FOLDER = Path(__file__).parent
FILES = {name: _FOLDER / f"{name}_calibration.json" for name in NAMES}

# How often a running process looks for a newer measurement.
CHECK_SECONDS = 600

DATABASE = "DATABASE"
FILE = "FILE"


@dataclass(frozen=True)
class Calibration:
    name: str
    data: dict[str, Any]
    source: str                      # DATABASE, or FILE until the first measurement is stored
    period_from: date | None = None
    period_to: date | None = None
    computed_at: datetime | None = None
    runs: int = 0                    # measurements stored so far


_loaded: dict[str, Calibration] = {}
_checked_at = -math.inf


@lru_cache(maxsize=len(NAMES))
def _file(name: str) -> dict[str, Any] | None:
    path = FILES[name]
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def current(name: str) -> dict[str, Any] | None:
    """The figures in use: the latest stored measurement, else the shipped file."""
    found = _loaded.get(name)
    return found.data if found is not None else _file(name)


def in_use(name: str) -> Calibration | None:
    found = _loaded.get(name)
    if found is not None:
        return found
    data = _file(name)
    return Calibration(name=name, data=data, source=FILE) if data is not None else None


def forget() -> None:
    """Drop what was read, so the next check reads the table again (tests, saves)."""
    global _checked_at
    _loaded.clear()
    _checked_at = -math.inf


_EXISTS = sa.text("SELECT to_regclass('analytics_calibrations') IS NOT NULL")
_LATEST = sa.text(
    """
    SELECT DISTINCT ON (name) name, data, period_from, period_to, computed_at,
           COUNT(*) OVER (PARTITION BY name) AS runs
    FROM analytics_calibrations
    ORDER BY name, computed_at DESC, id DESC
    """
)


async def read_latest(conn: AsyncConnection) -> dict[str, Calibration]:
    if not (await conn.execute(_EXISTS)).scalar():
        return {}
    return {
        row.name: Calibration(
            name=row.name, data=row.data, source=DATABASE, period_from=row.period_from,
            period_to=row.period_to, computed_at=row.computed_at, runs=row.runs,
        )
        for row in (await conn.execute(_LATEST)).all() if row.name in NAMES
    }


async def refresh_if_stale(conn: AsyncConnection, *, max_age: float = CHECK_SECONDS) -> None:
    """Read the latest measurements when the last look is older than `max_age`.

    Runs inside a savepoint, so a failure (a database without the table's
    grant, say) never spoils the caller's transaction; the figures in use stay."""
    global _loaded, _checked_at
    now = time.monotonic()
    if now - _checked_at < max_age:
        return
    _checked_at = now  # concurrent callers do not read it again meanwhile
    try:
        async with conn.begin_nested():
            _loaded = await read_latest(conn)
    except Exception:  # noqa: BLE001 - answers go on with the figures in use
        logger.warning("could not read analytics_calibrations; keeping the figures in use", exc_info=True)


_SAVE = sa.text(
    """
    INSERT INTO analytics_calibrations (name, period_from, period_to, data)
    VALUES (:name, :period_from, :period_to, CAST(:data AS jsonb))
    """
)
_LAST_RUN = sa.text("SELECT MAX(computed_at) FROM analytics_calibrations WHERE name = :name")


async def save(
    conn: AsyncConnection, name: str, data: dict[str, Any], *, period_from: date | None, period_to: date | None,
) -> None:
    if name not in NAMES:
        raise ValueError(f"unknown calibration {name!r}")
    await conn.execute(_SAVE, {
        "name": name, "period_from": period_from, "period_to": period_to,
        "data": json.dumps(data, ensure_ascii=False, default=str),
    })
    forget()


async def last_run(conn: AsyncConnection, name: str) -> datetime | None:
    if not (await conn.execute(_EXISTS)).scalar():
        return None
    return (await conn.execute(_LAST_RUN, {"name": name})).scalar()
