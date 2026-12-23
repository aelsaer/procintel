"""Every number in an answer must come from what the tools returned.

The model may round ("4,8 εκ. €" for 4.825.568) or turn a ratio into a
percentage, but not compute a new total or invent a count. Dates, years, list
markers and small counts pass; a ΑΦΜ or CPV code must appear exactly.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

_DATE = re.compile(
    r"\b\d{1,2}/\d{1,2}/\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}\.\d{1,2}\.\d{4}\b"
    r"|\b\d{1,2}:\d{2}(?::\d{2})?\b"  # times: "31/12/2026 15:00"
)
_LIST_MARKER = re.compile(r"(?m)^\s*\d{1,2}[.)]\s")
# 1.234.567,89 | 1234567 | 12,5 | 12.5 | 4.8 — then an optional scale or percent sign.
_NUMBER = re.compile(
    r"(?<![\w.,])(\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:[.,]\d+)?)"
    r"(\s*(?:%|εκατ\.?|εκ\.?|δισ\.?|χιλ\.?|k\b|m\b))?",
    re.IGNORECASE,
)
_SCALES = {"εκ": 1e6, "εκατ": 1e6, "m": 1e6, "δισ": 1e9, "χιλ": 1e3, "k": 1e3}
SMALL = 10  # "3 παρατηρήσεις", "2 φορείς": too common to police
_EXACT_DIGITS = 8  # ΑΦΜ (9 digits), CPV codes (8): never rounded


def _parse(token: str) -> tuple[float, int] | None:
    """Value and decimals shown: Greek "1.234,5" and plain "1234.5" both work."""
    text = token
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?", text):
        text = text.replace(".", "").replace(",", ".")
    else:
        text = text.replace(",", ".")
    try:
        value = float(Decimal(text))
    except (InvalidOperation, ValueError):
        return None
    decimals = len(text.split(".", 1)[1]) if "." in text else 0
    return value, decimals


def source_numbers(sources: Iterable[Any]) -> list[float]:
    """Every number in tool results (nested JSON, numeric strings) and in the conversation."""
    return _collect(sources)[0]


def _collect(sources: Iterable[Any]) -> tuple[list[float], set[str]]:
    """The numbers, and every run of digits as written ("094434127" keeps its zero)."""
    found: list[float] = []
    digits: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, bool) or value is None:
            return
        if isinstance(value, (int, float, Decimal)):
            found.append(float(value))
            if float(value) == int(value):
                digits.add(str(int(value)))
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)
        elif isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith(("{", "[")):
                try:
                    walk(json.loads(stripped))
                    return
                except ValueError:
                    pass
            digits.update(re.findall(r"\d+", stripped))
            for match in _NUMBER.finditer(_DATE.sub(" ", stripped)):
                parsed = _parse(match.group(1))
                if parsed:
                    found.append(parsed[0])

    for source in sources:
        walk(source)
    return found, digits


def _matches(value: float, decimals: int, scale: float, percent: bool, sources: list[float]) -> bool:
    candidates = [value * scale]
    if percent:
        candidates.append(value / 100)  # a ratio shown as a percentage
    for candidate in candidates:
        shown_step = 10 ** (-decimals) * (scale if not percent else 1)
        for source in sources:
            if source == candidate:
                return True
            reference = abs(source) or 1.0
            if abs(source - candidate) <= shown_step / 2 + 1e-9:
                return True
            if percent and candidate == value / 100 and abs(source - candidate) <= 0.005 + 1e-9:
                return True
            if abs(source - candidate) / reference <= 0.006:
                return True
    return False


def unverified_numbers(answer: str, sources: Iterable[Any]) -> list[str]:
    """Numbers in `answer` that no source supports, as written."""
    pool, exact = _collect(sources)
    text = _LIST_MARKER.sub(" ", _DATE.sub(" ", answer))
    missing: list[str] = []
    for match in _NUMBER.finditer(text):
        raw, suffix = match.group(1), (match.group(2) or "").strip().lower().rstrip(".")
        if re.fullmatch(r"\d+", raw) and len(raw) >= _EXACT_DIGITS:
            if raw not in exact:
                missing.append(raw)
            continue
        parsed = _parse(raw)
        if parsed is None:
            continue
        value, decimals = parsed
        percent = suffix == "%"
        scale = _SCALES.get(suffix, 1.0)
        if not percent and scale == 1.0 and decimals == 0 and (value <= SMALL or 1990 <= value <= 2100):
            continue
        if not _matches(value, decimals, scale, percent, pool):
            missing.append(match.group(0).strip())
    return list(dict.fromkeys(missing))
