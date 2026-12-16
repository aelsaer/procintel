"""ΓΕΜΗ filings (the public "documents" list of a company).

Each registered decision becomes one row: what kind of filing it is
(financial statements, board, capital, statutes, other), the fiscal year for
financial statements, the dates and the official download link. The free-text
summary is kept only for financial, capital and statutes filings; board
filings name people, so for those only the subject label is kept (the
structured ΓΕΜΗ person records already hold the roles).

The subject says what was filed; the summary is often ΓΕΜΗ's name for the
application type ("AE - (Αυτοματοποιημένη Καταχώριση) Ισολογισμός Χρήσης
2019 και μετά Με εκλογή ελεγκτών"), shared by the statements and the
auditor election filed with them, and its year is the first year the type
applies to, not the year filed. So the subject decides the kind, and the
fiscal year comes from the date of the decision unless free text names one.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from .text import fold

FINANCIAL_STATEMENTS = "FINANCIAL_STATEMENTS"
BOARD = "BOARD"
CAPITAL = "CAPITAL"
STATUTES = "STATUTES"
OTHER = "OTHER"
SUMMARY_KINDS = {FINANCIAL_STATEMENTS, CAPITAL, STATUTES}

_YEAR = re.compile(r"\b(19[89]\d|20[0-4]\d)\b")
# Folded summaries that are ΓΕΜΗ application-type names, not free text.
_APPLICATION_TYPE = re.compile(r"ΑΥΤΟΜΑΤΟΠΟΙΗΜΕΝΗ ΚΑΤΑΧΩΡΙΣΗ|ΑΙΤΗΣΗ ΚΑΤΑΧΩΡ|ΑΦΟΡΑ|ΚΑΙ (?:ΜΕΤΑ|META)\b|XBRL")
_AUDITORS = "ΕΛΕΓΚΤ"
_KIND_STEMS = (
    (FINANCIAL_STATEMENTS, ("ΙΣΟΛΟΓΙΣΜ", "ΟΙΚΟΝΟΜΙΚΕΣ ΚΑΤΑΣΤΑΣΕΙΣ", "ΟΙΚΟΝΟΜΙΚΩΝ ΚΑΤΑΣΤΑΣΕΩΝ", "ΧΡΗΜΑΤΟΟΙΚΟΝΟΜΙΚ")),
    (CAPITAL, ("ΚΕΦΑΛΑΙ",)),
    (BOARD, ("ΔΙΟΙΚΗΤΙΚ", "ΔΙΑΧΕΙΡΙΣΤ", "ΕΚΠΡΟΣΩΠΗΣ", "ΣΥΓΚΡΟΤΗΣΗ ΣΕ ΣΩΜΑ", "ΕΚΛΟΓΗ ΜΕΛΩΝ", "ΔΣ ")),
    (STATUTES, ("ΚΑΤΑΣΤΑΤΙΚ", "ΤΡΟΠΟΠΟΙΗΣΗ", "ΣΥΣΤΑΣΗ", "ΜΕΤΑΤΡΟΠΗ", "ΕΔΡΑΣ")),
)


@dataclass(frozen=True)
class Filing:
    reference: str
    kind: str
    fiscal_year: int | None
    subject: str | None
    summary: str | None
    decided_on: date | None
    registered_on: date | None
    document_url: str | None


def _date(value: Any) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _kind_of(text: str) -> str | None:
    padded = f" {text} "
    for kind, stems in _KIND_STEMS:
        if any(stem in padded for stem in stems):
            return kind
    return None


def classify(subject: str | None, summary: str | None) -> str:
    """The subject decides; the summary only when the subject names no kind.
    An auditor election is not the statements it is filed with."""
    folded_subject = fold(subject or "")
    kind = _kind_of(folded_subject)
    if kind == STATUTES:
        # "Τροποποίηση καταστατικού" says little; a free-text summary shows when
        # the amendment changes the share capital ("ΜΕΙΩΣΗ ΜΕΤΟΧΙΚΟΥ ΚΕΦΑΛΑΙΟΥ").
        # Application types mention capital only as a fee band ("με κεφάλαιο
        # άνω των 3 εκατ.").
        folded_summary = fold(summary or "")
        if "ΚΕΦΑΛΑΙ" in folded_summary and not _APPLICATION_TYPE.search(folded_summary):
            return CAPITAL
    if kind:
        return kind
    if _AUDITORS in folded_subject:
        return OTHER
    return _kind_of(fold(summary or "")) or OTHER


def fiscal_year(summary: str | None, decided_on: date | None, registered_on: date | None = None) -> int | None:
    """The year the statements cover. A general meeting approves the
    previous year's statements, so the decision (or registration) date is
    the guide; a year in free text ("… χρήσης 2014") wins when plausible."""
    reference = decided_on or registered_on
    folded = fold(summary or "")
    if folded and not _APPLICATION_TYPE.search(folded):
        anchor = folded.find("ΧΡΗΣΗ")
        match = _YEAR.search(folded, anchor) if anchor >= 0 else _YEAR.search(folded)
        if match:
            year = int(match.group(1))
            if reference is None or reference.year - 3 <= year <= reference.year:
                return year
    return reference.year - 1 if reference else None


def decision_items(body: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for key in ("decision", "decisions", "publication", "publications", "companyDocuments", "documents"):
        value = body.get(key)
        if isinstance(value, list):
            items.extend(item for item in value if isinstance(item, dict))
    return items


def parse_filings(body: dict[str, Any]) -> list[Filing]:
    filings: dict[str, Filing] = {}
    for item in decision_items(body):
        url = item.get("assemblyDecisionUrl") or item.get("url") or item.get("downloadUrl")
        reference = str(item.get("kak") or item.get("referenceKak") or "").strip()
        if not reference and url:
            reference = "url:" + hashlib.sha256(str(url).encode()).hexdigest()[:24]
        if not reference:
            continue
        subject = item.get("decisionSubject") or item.get("subject")
        summary = item.get("summary")
        kind = classify(subject, summary)
        decided = _date(item.get("dateAssemblyDecided"))
        registered = _date(item.get("dateRegistrated") or item.get("dateAnnounced"))
        filings.setdefault(reference, Filing(
            reference=reference,
            kind=kind,
            fiscal_year=fiscal_year(summary, decided, registered) if kind == FINANCIAL_STATEMENTS else None,
            subject=str(subject)[:300] if subject else None,
            summary=str(summary)[:600] if summary and kind in SUMMARY_KINDS else None,
            decided_on=decided,
            registered_on=registered,
            document_url=str(url) if url and str(url).startswith("https://") else None,
        ))
    return list(filings.values())
