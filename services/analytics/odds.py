"""How often a company new to the buyer wins a tender like this one.

Two facts carry the answer: the share of comparable awards that went to
suppliers the buyer had never used before, and the same share over everything
this buyer awarded. Their average, lowered when one company keeps winning this
buyer's comparable awards, ranks past tenders well (see
docs/architecture/verdict.md).

The raw average is not a chance: with a few months of awards loaded, old
suppliers still look new. `odds_calibration.json` therefore says what really
happened to past tenders with the same score and the same depth of history.
It is measured every month by the nightly cycle (services/analytics/recalibrate.py,
or by hand with `scripts/backtest_bid_signals.py --calibrate`) from one half of
the sample and checked on the other half. Without a calibration for the loaded
depth there is no estimate.

A buyer awarding this kind of work for the first time (in the loaded history)
has no current supplier to keep it, and newcomers win about half of those
tenders against one in six otherwise. The two kinds are calibrated apart
(`first_purchase_bands`, `bought_before_bands`); `bands` keeps all tenders
together, for a calibration made before the split and for older code.

This is a base rate for newcomers as a group, not the reader's own chance.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import calibrations

# The figures shipped with the code; the nightly cycle stores newer ones
# (services/analytics/calibrations.py).
CALIBRATION_PATH = calibrations.FILES["odds"]

# Below LOCKED_BELOW newcomers practically never win; from OPEN_FROM at least
# one tender in five goes to one.
LOCKED_BELOW = 8.0
OPEN_FROM = 20.0

LONG_STREAK = 3
_STREAK_FACTORS = ((4, 0.35), (LONG_STREAK, 0.5), (2, 0.8))
SCORE_EDGES = (20.0, 30.0, 35.0, 40.0, 50.0, 60.0, 75.0, 101.0)
MIN_BIN_TENDERS = 60
FULL_HISTORY_MONTHS = 12


@dataclass(frozen=True)
class Odds:
    score: float
    newcomer_pct: float   # of past tenders in the same score band, won by a newcomer
    tenders: int          # how many past tenders that band holds
    first_purchase: bool = False  # measured on buyers awarding this kind of work for the first time


def odds_score(group_newcomer_pct: float, buyer_newcomer_pct: float | None, streak: int) -> float:
    rates = [group_newcomer_pct] + ([buyer_newcomer_pct] if buyer_newcomer_pct is not None else [])
    factor = next((factor for wins, factor in _STREAK_FACTORS if streak >= wins), 1.0)
    return round(sum(rates) / len(rates) * factor, 2)


def calibrate(samples: list[tuple[float, bool]]) -> list[dict[str, Any]]:
    """Score bands with the observed newcomer share, never falling as the score rises.

    Thin bands and bands that break the order are merged with their neighbour."""
    bands: list[list[float]] = []  # [upper edge, tenders, newcomer wins]
    lower = 0.0
    for edge in SCORE_EDGES:
        hits = [won for score, won in samples if lower <= score < edge]
        bands.append([edge, len(hits), sum(hits)])
        lower = edge
    merged: list[list[float]] = []
    for band in bands:
        merged.append(band)
        while len(merged) > 1 and (
            merged[-2][1] < MIN_BIN_TENDERS
            or merged[-2][2] * merged[-1][1] > merged[-1][2] * merged[-2][1]
        ):
            upper = merged.pop()
            merged[-1] = [upper[0], merged[-1][1] + upper[1], merged[-1][2] + upper[2]]
    if len(merged) > 1 and merged[-1][1] < MIN_BIN_TENDERS:
        upper = merged.pop()
        merged[-1] = [upper[0], merged[-1][1] + upper[1], merged[-1][2] + upper[2]]
    return [
        {"below": edge, "tenders": int(count), "newcomer_pct": round(100 * wins / count, 1)}
        for edge, count, wins in merged if count
    ]


def load_calibration() -> tuple[dict[str, Any], ...]:
    data = calibrations.current("odds")
    return tuple(data["entries"]) if data else ()


def find_entry(
    entries: tuple[dict[str, Any], ...], *, procedures: str, history_months: int,
) -> dict[str, Any] | None:
    """The deepest calibration that describes this much history.

    One made on less than a year is valid only at its own depth; from a year
    on, deeper history hardly changes who counts as new."""
    usable = [
        entry for entry in entries
        if entry["procedures"] == procedures and entry["min_history_months"] <= history_months
        and (entry["max_history_months"] >= FULL_HISTORY_MONTHS or history_months <= entry["max_history_months"])
    ]
    return max(usable, key=lambda entry: entry["min_history_months"], default=None)


def usable_months(
    *, procedures: str, history_months: int, entries: tuple[dict[str, Any], ...] | None = None,
) -> int:
    """How many of the loaded months to look at: as many as a calibration describes.

    History grows while older years are loading. Until the next calibration run
    the newest months that the last one describes are used, not more."""
    entries = load_calibration() if entries is None else entries
    if find_entry(entries, procedures=procedures, history_months=history_months):
        return history_months
    return max((entry["max_history_months"] for entry in entries
                if entry["procedures"] == procedures and entry["max_history_months"] < history_months),
               default=history_months)


def estimate(
    *, group_newcomer_pct: float | None, buyer_newcomer_pct: float | None, streak: int,
    procedures: str, history_months: int, entries: tuple[dict[str, Any], ...] | None = None,
    first_purchase: bool = False,
) -> Odds | None:
    if group_newcomer_pct is None:
        return None
    entry = find_entry(
        load_calibration() if entries is None else entries, procedures=procedures, history_months=history_months,
    )
    if entry is None:
        return None
    score = odds_score(group_newcomer_pct, buyer_newcomer_pct, streak)
    own = bool(first_purchase and entry.get("first_purchase_bands"))
    bands = entry["first_purchase_bands"] if own else (
        entry.get("bought_before_bands") if not first_purchase and entry.get("bought_before_bands") else entry["bands"]
    )
    band = next((band for band in bands if score < band["below"]), bands[-1])
    return Odds(score=score, newcomer_pct=band["newcomer_pct"], tenders=band["tenders"], first_purchase=own)


def in_words(pct: float, *, feminine: bool = False) -> str:
    """A chance people can picture: "3 στους 100", "1 στους 4".

    `feminine` for counts of feminine nouns: "1 στις 4" (αναθέσεις)."""
    words = _in_words(pct)
    if feminine:
        words = words.replace("τους μισούς", "τις μισές").replace("στους", "στις").replace("κανέναν", "καμία")
    return words


def _in_words(pct: float) -> str:
    if pct < 1:
        return "σχεδόν κανέναν"
    if pct < 10:
        return f"περίπου {pct:.0f} στους 100"
    for share, words in ((87, "σχεδόν 9 στους 10"), (72, "περίπου 3 στους 4"), (62, "περίπου 2 στους 3"),
                         (55, "περίπου 6 στους 10"), (45, "περίπου τους μισούς"), (38, "περίπου 4 στους 10"),
                         (30, "περίπου 1 στους 3"), (23, "περίπου 1 στους 4"), (17, "περίπου 1 στους 5")):
        if pct >= share:
            return words
    return "περίπου 1 στους 7" if pct >= 12.5 else "περίπου 1 στους 10"
