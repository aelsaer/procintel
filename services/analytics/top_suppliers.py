"""Who won the most contracts, and the CPV codes and title test for a subject.

Counts contracts and awards, never payment orders, once per tender, by count
or by value. Sole traders are counted but not named (spec §41.2): their name
and ΑΦΜ identify a person.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from services.analytics.market_scope import AFM_SQL, LEGAL_FORM_SQL, PLAUSIBLE_AMOUNT, Scope, award_ctes
from services.search_index.lexical import (
    normalize_lexical_text,
    query_concept_pattern,
    stem_lexical_token,
)
from services.web_intel.names import looks_like_company

COUNT, VALUE = "COUNT", "VALUE"
SOLE_TRADER = "Ατομική επιχείρηση (δεν εμφανίζεται το όνομα)"
# Words between two topic words in a CPV description: "υποστήριξης του λογισμικού".
_PHRASE_GAP = 2
_WORD = "[a-z0-9α-ω]"


def _stems(topic: str) -> list[str]:
    return [stem_lexical_token(token) for token in normalize_lexical_text(topic).split() if len(token) > 3]


def phrase_pattern(topic: str) -> str | None:
    """Topic words in order and close together, for CPV descriptions.

    All words anywhere is too loose there: 72000000 ("... ανάπτυξη λογισμικού,
    Διαδίκτυο και υποστήριξη") would make "υποστήριξη λογισμικού" all of IT."""
    stems = [re.escape(stem) for stem in _stems(topic)]
    if not stems:
        return None
    gap = f"( {_WORD}+){{0,{_PHRASE_GAP}}} "
    return "(^| )" + gap.join(f"{stem}{_WORD}*" for stem in stems) + "( |$)"


def cpv_prefix(code: str) -> str:
    """The code's own level: 72261000 → 72261, 90000000 → 90 (never "9", which is 90–99)."""
    return code[: max(2, len(code.rstrip("0")))]


def cpv_patterns(matched: list[str], catalogue: list[str]) -> list[str]:
    """LIKE patterns for the matched codes, as few as possible.

    A matched code counts with all its sub-codes, unless some of its sub-codes
    matched too: then it counts only as itself (90000000 holds cleaning and
    sewage alike) and its matched sub-codes count with theirs. The codes in
    scope are then written as the broadest prefixes wholly in scope; acts carry
    the code with its check digit ("72261000-6"), so a lone code is "72261000%".
    Hundreds of patterns would take 20 s on act_cpv_codes; this keeps tens."""
    matched_set = set(matched)
    in_scope: set[str] = set()
    for code in matched:
        prefix = cpv_prefix(code)
        below = [other for other in matched_set if other != code and other.startswith(prefix)]
        if below:
            in_scope.add(code)
        else:
            in_scope.update(other for other in catalogue if other.startswith(prefix))
            in_scope.add(code)
    patterns: list[str] = []
    covered: list[str] = []
    for code in sorted(in_scope, key=lambda item: (len(cpv_prefix(item)), item)):
        if any(code.startswith(prefix) for prefix in covered):
            continue
        prefix = cpv_prefix(code)
        if all(other in in_scope for other in catalogue if other.startswith(prefix)):
            patterns.append(prefix + "%")
            covered.append(prefix)
        else:
            patterns.append(code + "%")
    return patterns


@dataclass(frozen=True)
class TopicScope:
    """CPV codes whose description names the topic, and the title test for it."""

    topic: str
    cpv_codes: list[tuple[str, str]]  # (code, Greek description), the broadest matched ones
    title_pattern: str | None
    title_prefilters: list[str]  # one LIKE per word, so the trigram index narrows first
    patterns: tuple[str, ...] = ()  # LIKE patterns on act CPV codes, from `cpv_patterns`
    # Broad codes counted only as themselves, because some of their sub-codes name the topic
    # and the rest do not.
    exact_codes: frozenset[str] = frozenset()

    @property
    def cpv_likes(self) -> list[str]:
        return list(self.patterns)


async def topic_scope(conn: AsyncConnection, topic: str, *, also: tuple[str, ...] | list[str] = ()) -> TopicScope:
    """CPV codes named by the topic or by another wording of it (`also`: the catalogue
    says "καθαρισμός σχολείων" where people say "καθαριότητα σχολείων"), and the title
    test for the topic itself."""
    # Another wording must be specific: "καθαρισμός" alone is also water purification.
    wordings = [topic, *(wording for wording in also if len(_stems(wording)) >= 2)]
    patterns = list(dict.fromkeys(p for wording in wordings if (p := phrase_pattern(wording))))
    rows = []
    if patterns:
        rows = (
            await conn.execute(
                sa.text(
                    """
                    SELECT code, description_el FROM cpv_codes
                    -- "εκτός από ... λογισμικού" names what a code leaves out: 30000000 and
                    -- 51000000 would make "λογισμικό" all office machines and installations.
                    WHERE regexp_replace(procintel_normalize_lexical(description_el), '(^| )εκτο[σς] .*$', '')
                          ~* ANY(CAST(:patterns AS TEXT[]))
                    ORDER BY code
                    """
                ),
                {"patterns": patterns},
            )
        ).all()
    matched = [code for code, _ in rows]
    catalogue: list[str] = []
    if matched:
        catalogue = list((await conn.execute(
            sa.text("SELECT code FROM cpv_codes WHERE LEFT(code, 2) = ANY(CAST(:divisions AS TEXT[]))"),
            {"divisions": sorted({code[:2] for code in matched})},
        )).scalars())
    exact = frozenset(
        code for code in matched
        if any(other != code and other.startswith(cpv_prefix(code)) for other in matched)
    )
    # For the user: the broadest matched codes.
    kept: list[tuple[str, str]] = []
    for code, description in rows:
        if not any(code.startswith(cpv_prefix(other)) for other, _ in kept if other not in exact):
            kept.append((code, description))
    # Only short words ("και για"): no title test, or every title would match.
    title_pattern = query_concept_pattern(topic) if _stems(topic) else None
    return TopicScope(
        topic=topic,
        cpv_codes=kept,
        patterns=tuple(cpv_patterns(matched, catalogue)),
        exact_codes=frozenset(code for code, _ in kept if code in exact),
        title_pattern=title_pattern,
        title_prefilters=[f"%{stem}%" for stem in _stems(topic)] if title_pattern else [],
    )


async def top_suppliers(
    conn: AsyncConnection,
    *,
    cpv_likes: list[str] | tuple[str, ...] = (),
    title_patterns: list[str] | tuple[str, ...] = (),
    title_prefilters: list[str] | tuple[str, ...] = (),
    match_all: bool = False,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    nuts_code: str | None = None,
    municipality_like: str | None = None,
    amount_min: Decimal | None = None,
    buyer_id: str | None = None,
    order: str = COUNT,
    limit: int = 20,
    public: bool = True,
) -> list[dict[str, Any]]:
    """Suppliers ranked by tenders won (or value) among contracts and awards.

    A tender counts once per supplier, at the supplier's amounts on its
    contracts (or on its award when no contract is published). Without CPV codes
    or title patterns every contract counts. Each row carries `suppliers_total`, the
    number of suppliers before the limit. `public=False` keeps sole traders' names (the
    pages show the public record as it is; the chat does not)."""
    scope = Scope(
        cpv_likes=tuple(cpv_likes), title_patterns=tuple(title_patterns), title_prefilters=tuple(title_prefilters),
        match_all=match_all, date_from=date_from, date_to=date_to, nuts_code=nuts_code,
        municipality_like=municipality_like, buyer_id=buyer_id,
    )
    ctes, params = award_ctes(scope)
    ordering = (
        "recorded_value DESC NULLS LAST, contracts DESC"
        if order == VALUE
        else "contracts DESC, recorded_value DESC NULLS LAST"
    )
    rows = (
        await conn.execute(
            sa.text(
                f"""
                {ctes}, per_act AS (
                    SELECT w.id, w.award_key, party.entity_id,
                           MAX(COALESCE(CASE WHEN party.amount <= {PLAUSIBLE_AMOUNT} THEN party.amount END,
                                        w.amount_net, w.amount_gross)) AS amount
                    FROM awards w
                    JOIN act_parties party ON party.act_id = w.id
                    WHERE party.party_role IN ('SUPPLIER', 'CONTRACTOR')
                      AND party.entity_id IS NOT NULL
                    GROUP BY w.id, w.award_key, party.entity_id
                ), per_tender AS (
                    SELECT entity_id, award_key, SUM(amount) AS amount
                    FROM per_act GROUP BY entity_id, award_key
                ), ranked AS (
                    SELECT entity_id, COUNT(*) AS contracts, SUM(amount) AS recorded_value,
                           COUNT(*) OVER () AS suppliers_total
                    FROM per_tender
                    WHERE CAST(:amount_min AS NUMERIC) IS NULL OR COALESCE(amount, 0) >= CAST(:amount_min AS NUMERIC)
                    GROUP BY entity_id
                    ORDER BY {ordering}
                    LIMIT :limit
                )
                SELECT r.entity_id, e.canonical_name, r.contracts, r.recorded_value, r.suppliers_total,
                       {AFM_SQL.format(entity="r.entity_id")} AS afm,
                       {LEGAL_FORM_SQL.format(entity="r.entity_id")} AS legal_form
                FROM ranked r JOIN entities e ON e.id = r.entity_id
                ORDER BY {ordering}, e.canonical_name
                """
            ),
            {**params, "amount_min": amount_min, "limit": limit},
        )
    ).mappings().all()
    if not public:
        return [{**dict(row), "entity_id": str(row["entity_id"]), "contracts": int(row["contracts"]),
                 "suppliers_total": int(row["suppliers_total"])} for row in rows]
    return [{**public_row(dict(row)), "suppliers_total": int(row["suppliers_total"])} for row in rows]


def public_row(row: dict[str, Any]) -> dict[str, Any]:
    """The row as the chat may show it: a sole trader keeps its counts, not its name or ΑΦΜ."""
    company = looks_like_company(row.get("canonical_name"), legal_form=row.get("legal_form"))
    return {
        "entity_id": str(row["entity_id"]) if company else None,
        "canonical_name": row.get("canonical_name") if company else SOLE_TRADER,
        "afm": row.get("afm") if company else None,
        "contracts": int(row.get("contracts") or 0),
        "recorded_value": row.get("recorded_value"),
        "sole_trader": not company,
    }
