"""Companies recorded under a mistyped ΑΦΜ, and the company each most likely is.

A buyer types a supplier's ΑΦΜ by hand. A slip gives a number that fails the
check digit, and the loader keeps it as a separate company: its awards and
payments are missing from the real company's history, which distorts "who will
I face" and the newcomer odds.

`suggest` finds, for one such company, the registered company it most likely
is: a valid ΑΦΜ one keystroke away (a digit different, two swapped, one
missing or extra), or the same name. `merge_rule` says which suggestions are
safe to merge without a person:

- TYPO: a one-keystroke ΑΦΜ whose company has a matching name, and only one
  such company;
- SAME_REGISTERED_NAME: the very same company name with the same legal form
  (Α.Ε., Ε.Π.Ε., Ι.Κ.Ε.…) and only one company of that name. People share
  names; registered company names do not, but "ΑΝΕΛΙΞΗ Ο.Ε." and "ΑΝΕΛΙΞΗ
  Ι.Κ.Ε." are two companies.

Everything else stays apart: foreign VAT numbers, two ΑΦΜ in one field (most
often a joint bid), several possible companies, close digits with another name.
The rules and the review list of 19 December 2026 come from the same code
(`scripts/review_mistyped_afm.py`).
"""

from __future__ import annotations

import re
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from services.competitors.bidder_lists import legal_form_families, name_keys, similar_names
from services.ingestion.connectors.khmdhs.afm import valid_greek_afm

LIKELY = "likely the same company"
SEVERAL = "check: more than one possible company"
SAME_NAME_ONLY = "same name only: check"
SAME_NAME_SEVERAL = "same name, several companies: check"
DIGITS_ONLY = "digits close, name different: check"
FOREIGN_WITH_NAME = "foreign company; a Greek company has the same name (its branch?): keep apart unless sure"
FOREIGN = "foreign company, no Greek ΑΦΜ expected"
NONE = "no suggestion"
ORDER = (LIKELY, SEVERAL, SAME_NAME_ONLY, SAME_NAME_SEVERAL, DIGITS_ONLY, FOREIGN_WITH_NAME, FOREIGN, NONE)

TWO_IN_ONE = "two ΑΦΜ in one field"
SAME_NAME = "same name"

TYPO, SAME_REGISTERED_NAME = "TYPO", "SAME_REGISTERED_NAME"


@dataclass(frozen=True)
class Registered:
    """A company with a valid ΑΦΜ."""
    entity_id: uuid.UUID
    afm: str
    name: str
    entity_type: str
    has_gemi: bool = False
    acts: int = 0


@dataclass(frozen=True)
class Suspect:
    """A company whose only ΑΦΜ fails the check digit, and what it won or was paid."""
    entity_id: uuid.UUID
    afm_raw: str
    afm: str
    name: str
    entity_type: str
    awards: int = 0
    contract_value: Decimal = Decimal(0)
    payments: int = 0
    acts: int = 0
    first_seen: date | None = None
    last_seen: date | None = None


@dataclass(frozen=True)
class Suggestion:
    suspect: Suspect
    problem: str
    verdict: str
    best: Registered | None = None
    how: str | None = None
    others: tuple[tuple[Registered, str], ...] = field(default_factory=tuple)


class Registry:
    """Registered companies by ΑΦΜ and by name key."""

    def __init__(self, companies: list[Registered]) -> None:
        self.by_afm: dict[str, Registered] = {}
        for company in companies:
            self.by_afm.setdefault(company.afm, company)
        self.by_key: dict[str, set[str]] = defaultdict(set)
        for afm, company in self.by_afm.items():
            if company.entity_type == "COMPANY":
                for key in name_keys(company.name):
                    self.by_key[key].add(afm)


def one_keystroke_away(afm: str, registry: Registry) -> list[tuple[str, str]]:
    """Valid ΑΦΜ of known companies one keystroke from `afm`, with how."""
    found = []
    if len(afm) == 9:
        for index in range(9):
            for digit in "0123456789":
                if digit != afm[index]:
                    found.append((afm[:index] + digit + afm[index + 1:], "one digit different"))
        for index in range(8):
            if afm[index] != afm[index + 1]:
                found.append((afm[:index] + afm[index + 1] + afm[index] + afm[index + 2:], "two digits swapped"))
    elif len(afm) == 10:
        found = [(afm[:index] + afm[index + 1:], "one digit extra") for index in range(10)]
    elif len(afm) == 8:
        found = [(afm[:index] + digit + afm[index:], "one digit missing") for index in range(9) for digit in "0123456789"]
    seen, kept = set(), []
    for candidate, how in found:
        if candidate not in seen and valid_greek_afm(candidate) and candidate in registry.by_afm:
            seen.add(candidate)
            kept.append((candidate, how))
    return kept


def suggest(suspect: Suspect, registry: Registry) -> Suggestion:
    raw, afm, name = suspect.afm_raw.strip(), suspect.afm, suspect.name
    prefix = re.match(r"^\s*([A-Za-z]{2})", raw)
    candidates: list[tuple[str, str]] = []
    if prefix and prefix.group(1).upper() not in ("EL", "GR"):
        problem = "foreign VAT number recorded as Greek ΑΦΜ"
    elif re.search(r"\d{9}\D+\d{9}", raw) or (len(afm) == 18 and valid_greek_afm(afm[:9])):
        problem = TWO_IN_ONE
        candidates = [(part, how) for part, how in ((afm[:9], "first of the two"), (afm[9:], "second of the two"))
                      if part in registry.by_afm]
    elif len(afm) in (8, 9, 10):
        problem = {8: "ΑΦΜ one digit short", 9: "ΑΦΜ fails check digit", 10: "ΑΦΜ one digit long"}[len(afm)]
        candidates = one_keystroke_away(afm, registry)
    else:
        problem = f"not an ΑΦΜ ({len(afm)} digits)"
    by_name: set[str] = set()
    for key in name_keys(name):
        by_name |= registry.by_key.get(key, set())
    listed = {candidate for candidate, _ in candidates}
    candidates += [(candidate, SAME_NAME) for candidate in sorted(by_name) if candidate not in listed]

    def score(item: tuple[str, str]) -> tuple[bool, bool, bool, int]:
        candidate, how = item
        company = registry.by_afm[candidate]
        agrees = how == SAME_NAME or similar_names(name, company.name)
        return agrees, how != SAME_NAME, company.has_gemi, company.acts

    candidates.sort(key=score, reverse=True)
    agreeing = [item for item in candidates if score(item)[0]]
    best = candidates[0] if candidates else None
    foreign = problem.startswith("foreign")
    if foreign and best:
        verdict = FOREIGN_WITH_NAME
    elif best and score(best)[0] and score(best)[1]:
        companies = {registry.by_afm[candidate].entity_id for candidate, _ in agreeing}
        verdict = LIKELY if len(companies) == 1 else SEVERAL
    elif best and score(best)[0]:
        verdict = SAME_NAME_ONLY if len(by_name) == 1 else SAME_NAME_SEVERAL
    elif best:
        verdict = DIGITS_ONLY
    elif foreign:
        verdict = FOREIGN
    else:
        verdict = NONE
    return Suggestion(
        suspect=suspect, problem=problem, verdict=verdict,
        best=registry.by_afm[best[0]] if best else None, how=best[1] if best else None,
        others=tuple((registry.by_afm[candidate], how) for candidate, how in candidates[1:4]),
    )


def merge_rule(suggestion: Suggestion) -> str | None:
    """TYPO or SAME_REGISTERED_NAME when the suggestion is safe to merge, else None."""
    best, suspect = suggestion.best, suggestion.suspect
    if best is None or best.entity_id == suspect.entity_id:
        return None
    if suspect.entity_type != "COMPANY" or best.entity_type != "COMPANY":
        return None
    if suggestion.verdict == LIKELY and suggestion.problem != TWO_IN_ONE and suggestion.how != SAME_NAME:
        return TYPO
    if (
        suggestion.verdict == SAME_NAME_ONLY
        and legal_form_families(suspect.name)
        and legal_form_families(suspect.name) == legal_form_families(best.name)
        and _whole_key(suspect.name) is not None and _whole_key(suspect.name) == _whole_key(best.name)
    ):
        return SAME_REGISTERED_NAME
    return None


def _whole_key(name: str) -> str | None:
    keys = name_keys(name)
    return keys[0] if keys else None


_IDENTIFIERS = """
SELECT identifier.entity_id, identifier.value_raw, identifier.value_normalized, identifier.identifier_valid,
       entity.canonical_name, entity.entity_type
FROM entity_identifiers identifier
JOIN entities entity ON entity.id = identifier.entity_id
WHERE identifier.scheme = 'AFM' AND identifier.is_current AND entity.status = 'ACTIVE'
"""

_SUPPLIER_STATS = """
SELECT party.entity_id,
       count(*) FILTER (WHERE act.act_type IN ('AWARD', 'CONTRACT')) AS awards,
       coalesce(sum(party.amount) FILTER (WHERE act.act_type = 'CONTRACT'), 0) AS contract_value,
       count(*) FILTER (WHERE act.act_type = 'PAYMENT') AS payments,
       count(*) AS acts,
       min(act.submission_date) AS first_seen, max(act.submission_date) AS last_seen
FROM act_parties party
JOIN procurement_acts act ON act.id = party.act_id
WHERE party.party_role = 'SUPPLIER' AND party.entity_id = ANY(CAST(:ids AS uuid[]))
GROUP BY party.entity_id
"""


async def find_suggestions(conn: AsyncConnection) -> list[Suggestion]:
    """Every active company whose only ΑΦΜ fails the check digit and that won,
    signed or was paid, with the company it most likely is."""
    rows = (await conn.execute(sa.text(_IDENTIFIERS))).all()
    gemi = set((await conn.execute(sa.text(
        "SELECT DISTINCT entity_id FROM entity_identifiers WHERE scheme = 'GEMI'"
    ))).scalars())
    valid: dict[str, Any] = {}
    invalid, has_valid = [], set()
    for row in rows:
        if row.identifier_valid and valid_greek_afm(row.value_normalized):
            valid.setdefault(row.value_normalized, row)
            has_valid.add(row.entity_id)
        else:
            invalid.append(row)
    invalid = [row for row in invalid if row.entity_id not in has_valid and row.entity_type == "COMPANY"]
    ids = [str(entity_id) for entity_id in {row.entity_id for row in invalid} | {row.entity_id for row in valid.values()}]
    stats = {row.entity_id: row for row in (await conn.execute(sa.text(_SUPPLIER_STATS), {"ids": ids})).all()}

    registry = Registry([
        Registered(
            entity_id=row.entity_id, afm=afm, name=row.canonical_name, entity_type=row.entity_type,
            has_gemi=row.entity_id in gemi, acts=stats[row.entity_id].acts if row.entity_id in stats else 0,
        )
        for afm, row in valid.items()
    ])
    suggestions = []
    for row in invalid:
        found = stats.get(row.entity_id)
        if found is None:
            continue
        suggestions.append(suggest(Suspect(
            entity_id=row.entity_id, afm_raw=row.value_raw, afm=row.value_normalized, name=row.canonical_name,
            entity_type=row.entity_type, awards=found.awards, contract_value=found.contract_value,
            payments=found.payments, acts=found.acts, first_seen=found.first_seen, last_seen=found.last_seen,
        ), registry))
    suggestions.sort(key=lambda item: (ORDER.index(item.verdict), -item.suspect.awards, -item.suspect.contract_value))
    return suggestions
