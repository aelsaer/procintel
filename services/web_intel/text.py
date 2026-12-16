"""Greek-aware text normalisation shared by website facts and media matching."""

from __future__ import annotations

import re
import unicodedata

_NON_WORD = re.compile(r"[^0-9A-ZΑ-Ω&]+")


def fold(value: str) -> str:
    """Upper case without accents or punctuation, single spaces.

    "Δήμος Ηρακλείου" and "ΔΗΜΟΣ ΗΡΑΚΛΕΙΟΥ" fold to the same string; final
    sigma folds like any other sigma."""
    decomposed = unicodedata.normalize("NFD", value)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    upper = unicodedata.normalize("NFC", stripped).upper()
    return " ".join(_NON_WORD.sub(" ", upper).split())


def snippet(text: str, start: int, end: int, *, width: int = 300) -> str:
    """At most `width` characters of `text` around [start, end)."""
    span = end - start
    pad = max(0, (width - span) // 2)
    left = max(0, start - pad)
    right = min(len(text), end + pad)
    piece = " ".join(text[left:right].split())
    if left > 0:
        piece = "…" + piece
    if right < len(text):
        piece += "…"
    return piece[: width + 2]


def folded_index(text: str) -> tuple[str, list[int]]:
    """Fold `text` and keep, for each folded character, its offset in `text`,
    so a match in the folded string can be quoted from the original."""
    out: list[str] = []
    offsets: list[int] = []
    previous_space = True
    for index, ch in enumerate(text):
        folded = fold(ch) if ch.strip() else ""
        if not folded:
            if not previous_space:
                out.append(" ")
                offsets.append(index)
                previous_space = True
            continue
        for piece in folded:
            out.append(piece)
            offsets.append(index)
        previous_space = False
    if out and out[-1] == " ":
        out.pop()
        offsets.pop()
    return "".join(out), offsets
