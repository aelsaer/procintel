"""Has this buyer bought the same thing before, and from whom?

Many small requests are for something the buyer already has: support for its
software, a licence renewal, the yearly maintenance of a system. When a
request's title closely matches a contract the same buyer signed before, the
earlier supplier most often gets it again, because it knows the system or
sells the product. Measured on requests that ended in a direct award
(`scripts/backtest_repeat_purchase.py`): how often the earlier supplier got it
again, and how often a supplier new to the buyer did, per CPV division.

A call-off under a framework agreement goes only to the agreement's members, so
nobody else can get it whatever they offer.

Title matching is plain word overlap. It finds repeats that say what they are
("Συντήρηση λογισμικού ACE ERP"), not ones hidden behind a generic title
("Αίτημα ανάληψης υποχρέωσης").
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from services.analytics.quality_gate import eligible_act_sql

CALIBRATION_PATH = Path(__file__).with_name("repeat_purchase_calibration.json")

# Two titles describe the same purchase from this share of shared words on.
SIMILAR_FROM = 0.6
# Titles with fewer telling words than this are too generic to compare.
MIN_WORDS = 2
# Words are compared by their first letters, so Greek endings do not matter
# (ΣΥΝΤΗΡΗΣΗ, ΣΥΝΤΗΡΗΣΗΣ).
STEM = 6
# Division numbers are used only with this many measured repeats behind them.
MIN_CASES = 40
# How far back to look for the earlier contract. The calibration requests had
# 12 to 13.5 months of contracts before them, enough for a yearly renewal.
LOOKBACK_DAYS = 400

# Words every request uses; they say nothing about what is bought.
_COMMON = frozenset(
    """
    ΠΡΟΜΗΘΕΙΑ ΠΡΟΜΗΘΕΙΑΣ ΠΑΡΟΧΗ ΠΑΡΟΧΗΣ ΥΠΗΡΕΣΙΑ ΥΠΗΡΕΣΙΑΣ ΥΠΗΡΕΣΙΕΣ ΥΠΗΡΕΣΙΩΝ ΑΙΤΗΜΑ ΑΙΤΗΜΑΤΟΣ
    ΠΡΩΤΟΓΕΝΕΣ ΠΡΩΤΟΓΕΝΟΥΣ ΤΕΚΜΗΡΙΩΜΕΝΟ ΕΓΚΡΙΣΗ ΕΓΚΡΙΣΗΣ ΑΝΑΛΗΨΗ ΑΝΑΛΗΨΗΣ ΥΠΟΧΡΕΩΣΗΣ ΑΠΟΦΑΣΗ
    ΑΠΟΦΑΣΗΣ ΔΑΠΑΝΗ ΔΑΠΑΝΗΣ ΔΑΠΑΝΩΝ ΠΙΣΤΩΣΗΣ ΔΕΣΜΕΥΣΗ ΔΕΣΜΕΥΣΗΣ ΣΥΜΒΑΣΗ ΣΥΜΒΑΣΗΣ ΑΝΑΘΕΣΗ
    ΑΝΑΘΕΣΗΣ ΑΠΕΥΘΕΙΑΣ ΓΙΑ ΤΗΝ ΤΟΥ ΤΗΣ ΤΩΝ ΤΟΝ ΤΙΣ ΚΑΙ ΣΤΗΝ ΣΤΟΝ ΣΤΙΣ ΑΠΟ ΔΗΜΟΥ ΔΗΜΟΣ
    ΕΤΟΣ ΕΤΟΥΣ ΕΤΩΝ ΠΟΛΥΕΤΗΣ ΠΟΛΥΕΤΟΥΣ ΑΝΑΓΚΕΣ ΑΝΑΓΚΩΝ ΤΜΗΜΑΤΟΣ ΔΙΕΥΘΥΝΣΗΣ ΥΠΟΒΟΛΗ ΕΚΔΟΣΗΣ
    ΕΚΔΟΣΗ ΠΛΑΙΣΙΟ ΣΧΕΤΙΚΑ ΣΥΝΟΛΙΚΟΥ ΠΟΣΟΥ ΕΥΡΩ ΠΡΟΫΠΟΛΟΓΙΣΜΟΥ ΠΡΟΥΠΟΛΟΓΙΣΜΟΥ ΚΩΔΙΚΟ ΑΡΙΘΜ
    """.split()
)
_WORD = re.compile(r"[A-ZΑ-Ω0-9]{4,}")

# "ΣΥΜΦΩΝΙΑ ΠΛΑΙΣΙΟ 41/2023", "Σ-Π 4/22", "3ης Εκτελεστικής Σύμβασης", "(14η Εκτελεστική)".
_CALL_OFF = re.compile(r"ΣΥΜΦΩΝΙ\w*\s*[-–—]?\s*ΠΛΑΙΣΙ|\bΣ\s*[-/]\s*Π\s+\d|ΕΚΤΕΛΕΣΤΙΚ|FRAMEWORK")
# A request to set up a new agreement is open to everyone.
_NEW_AGREEMENT = re.compile(r"ΣΥΝΑΨ|ΔΙΑΓΩΝΙΣΜ|ΔΙΑΚΗΡΥΞ")


def plain(text: str | None) -> str:
    """Upper case without accents, so titles compare however they were typed."""
    decomposed = unicodedata.normalize("NFD", text or "")
    return "".join(char for char in decomposed if unicodedata.category(char) != "Mn").upper()


def title_words(title: str | None) -> frozenset[str]:
    return frozenset(
        word[:STEM] for word in _WORD.findall(plain(title)) if word not in _COMMON and not word.isdigit()
    )


def title_similarity(first: frozenset[str], second: frozenset[str]) -> float:
    """Shared words over all words; 0 when either title is too generic."""
    if len(first) < MIN_WORDS or len(second) < MIN_WORDS:
        return 0.0
    return len(first & second) / len(first | second)


def is_framework_call_off(title: str | None) -> bool:
    text = plain(title)
    return bool(_CALL_OFF.search(text)) and not _NEW_AGREEMENT.search(text)


@dataclass(frozen=True)
class EarlierContract:
    process_id: str
    signed_on: date
    title: str | None
    words: frozenset[str]
    supplier_ids: frozenset[str]
    supplier_names: tuple[str, ...] = ()


@dataclass(frozen=True)
class RepeatPurchase:
    """The buyer's earlier contract that this request repeats."""
    signed_on: date
    title: str | None
    supplier_ids: tuple[str, ...]
    supplier_names: tuple[str, ...]
    similarity: float


def find_repeat(
    title: str | None, earlier: Iterable[EarlierContract], *, before: date, process_id: str | None = None,
    similar_from: float = SIMILAR_FROM,
) -> RepeatPurchase | None:
    """The most similar earlier contract of the same buyer, if similar enough.
    The latest one wins a tie, as it is the one the buyer is renewing."""
    words = title_words(title)
    best: EarlierContract | None = None
    best_score = 0.0
    for contract in earlier:
        if contract.signed_on >= before or contract.process_id == process_id or not contract.supplier_ids:
            continue
        score = title_similarity(words, contract.words)
        if score >= similar_from and (score > best_score or (
            score == best_score and best is not None and contract.signed_on > best.signed_on
        )):
            best, best_score = contract, score
    if best is None:
        return None
    return RepeatPurchase(
        signed_on=best.signed_on, title=best.title, supplier_ids=tuple(sorted(best.supplier_ids)),
        supplier_names=best.supplier_names, similarity=round(best_score, 2),
    )


@lru_cache(maxsize=1)
def load_calibration() -> dict[str, Any]:
    if not CALIBRATION_PATH.exists():
        return {}
    return json.loads(CALIBRATION_PATH.read_text(encoding="utf-8"))


def repeat_odds(cpv_division: str | None, calibration: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """What happened to measured repeats in this CPV division (or in all, when
    the division has too few): `same_supplier_pct`, `new_supplier_pct`, `cases`."""
    calibration = load_calibration() if calibration is None else calibration
    division = (calibration.get("divisions") or {}).get(cpv_division or "")
    if division and division.get("cases", 0) >= MIN_CASES:
        return {"scope": cpv_division, **division}
    overall = calibration.get("overall")
    if overall and overall.get("cases", 0) >= MIN_CASES:
        return {"scope": None, **overall}
    return None


_EARLIER = sa.text(
    f"""
    SELECT process.buyer_entity_id AS buyer_id, a.process_id, a.submission_date AS signed_on, a.title,
           suppliers.ids AS supplier_ids, suppliers.names AS supplier_names
    FROM procurement_acts a
    JOIN procurement_processes process ON process.id = a.process_id
    JOIN LATERAL (
        SELECT ARRAY_AGG(DISTINCT party.entity_id) AS ids,
               ARRAY_AGG(DISTINCT supplier.canonical_name) AS names
        FROM act_parties party JOIN entities supplier ON supplier.id = party.entity_id
        WHERE party.act_id = a.id AND party.party_role IN ('SUPPLIER', 'CONTRACTOR')
          AND party.entity_id <> process.buyer_entity_id
    ) suppliers ON suppliers.ids IS NOT NULL
    WHERE process.buyer_entity_id = ANY(CAST(:buyer_ids AS UUID[]))
      AND a.act_type = 'CONTRACT' AND {eligible_act_sql("a")}
      AND a.submission_date >= CAST(:since AS DATE) AND a.submission_date < CAST(:until AS DATE)
    """
)


async def load_earlier_contracts(
    conn: AsyncConnection, buyer_ids: Iterable[str], *, since: date, until: date,
) -> dict[str, list[EarlierContract]]:
    """Each buyer's contracts signed in [since, until), with their suppliers."""
    ids = sorted({str(buyer) for buyer in buyer_ids if buyer})
    found: dict[str, list[EarlierContract]] = {}
    if not ids:
        return found
    result = await conn.execute(_EARLIER, {"buyer_ids": ids, "since": since, "until": until})
    for row in result.mappings():
        found.setdefault(str(row["buyer_id"]), []).append(EarlierContract(
            process_id=str(row["process_id"]), signed_on=row["signed_on"], title=row["title"],
            words=title_words(row["title"]), supplier_ids=frozenset(str(s) for s in row["supplier_ids"]),
            supplier_names=tuple(" ".join(str(name).replace(",", " ").split()) for name in row["supplier_names"] or ()),
        ))
    return found
