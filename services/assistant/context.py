"""Who is asking and what a question's words mean: the workspace, its profile,
the page's filters, a subject, a region and a period."""

from __future__ import annotations

import datetime as dt
import re
import uuid
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from services.analytics.market_scope import Scope
from services.analytics.top_suppliers import topic_scope
from services.search_index.lexical import (
    normalize_lexical_text,
    query_concept_pattern,
    taxonomy_cpv_patterns,
)

NUTS_RE = re.compile(r"^EL[0-9A-Z]{0,3}$", re.IGNORECASE)


@dataclass(frozen=True)
class Workspace:
    tenant_id: uuid.UUID
    company_name: str | None = None
    company_afm: str | None = None
    company_id: str | None = None
    cpv_prefixes: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    excluded_cpv_prefixes: tuple[str, ...] = ()


@dataclass(frozen=True)
class PageFilters:
    """The filters on the page the question was asked from."""

    date_from: dt.date | None = None
    date_to: dt.date | None = None
    nuts_code: str | None = None
    municipality: str | None = None
    amount_min: Decimal | None = None
    cpv_prefixes: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    taxonomy_match: str | None = None


@dataclass
class Context:
    conn: AsyncConnection
    workspace: Workspace
    page: PageFilters
    today: dt.date
    regions: list[dict[str, str]] = field(default_factory=list)


async def load_workspace(conn: AsyncConnection, tenant_id: uuid.UUID) -> Workspace:
    row = (await conn.execute(sa.text("""
        SELECT profile.company_name, profile.company_afm, profile.cpv_prefixes, profile.keywords,
               profile.excluded_cpv_prefixes,
               (SELECT i.entity_id FROM entity_identifiers i
                WHERE i.scheme = 'AFM' AND i.value_normalized = profile.company_afm AND i.is_current
                LIMIT 1) AS company_id
        FROM business_profiles profile WHERE profile.tenant_id = CAST(:tenant_id AS UUID)
    """), {"tenant_id": str(tenant_id)})).mappings().first()
    if row is None:
        return Workspace(tenant_id=tenant_id)
    return Workspace(
        tenant_id=tenant_id,
        company_name=row["company_name"],
        company_afm=row["company_afm"],
        company_id=str(row["company_id"]) if row["company_id"] else None,
        cpv_prefixes=tuple(row["cpv_prefixes"] or ()),
        keywords=tuple(row["keywords"] or ()),
        excluded_cpv_prefixes=tuple(row["excluded_cpv_prefixes"] or ()),
    )


# Latin capitals that look Greek: the NUTS table writes "Aττική" with a Latin A.
_LOOKALIKES = str.maketrans("ABEHIKMNOPTXYZ", "ΑΒΕΗΙΚΜΝΟΡΤΧΥΖ")


def greek_name(name: str | None) -> str:
    """The name with Latin look-alike letters in Greek words made Greek."""
    words = []
    for word in (name or "").split(" "):
        greek = any("\u0370" <= char <= "\u03ff" or "\u1f00" <= char <= "\u1fff" for char in word)
        words.append(word.translate(_LOOKALIKES) if greek else word)
    return " ".join(words)


async def load_regions(conn: AsyncConnection) -> list[dict[str, str]]:
    rows = (await conn.execute(sa.text(
        "SELECT code, name_el FROM nuts_areas WHERE level = 2 AND code LIKE 'EL%' ORDER BY code"
    ))).mappings().all()
    return [{"code": row["code"], "name": greek_name(row["name_el"])} for row in rows]


def resolve_region(context: Context, region: str | None) -> tuple[str | None, str | None]:
    """(NUTS code, name) for a code or a region's name; the page's region when none is given."""
    if not region or not region.strip():
        code = context.page.nuts_code
        name = next((item["name"] for item in context.regions if code and item["code"] == code.upper()), code)
        return code, name
    value = region.strip()
    if NUTS_RE.match(value):
        code = value.upper()
        return code, next((item["name"] for item in context.regions if item["code"] == code), code)
    wanted = normalize_lexical_text(value)
    for item in context.regions:
        name = normalize_lexical_text(item["name"])
        if wanted and (wanted in name or any(len(word) > 4 and word[:-1] in name for word in wanted.split())):
            return item["code"], item["name"]
    return None, None


class ToolRefusal(Exception):
    """A tool cannot answer as asked; `data` tells the model what to ask the user."""

    def __init__(self, data: dict[str, Any]):
        super().__init__(next(iter(data.values()), ""))
        self.data = data


@dataclass(frozen=True)
class Resolved:
    """A scope and the words that describe it to the user."""

    scope: Scope
    subject: str
    method: str
    period: str
    region: str | None = None
    notes: tuple[str, ...] = ()

    def describe(self) -> dict[str, Any]:
        return {"subject": self.subject, "period": self.period, "region": self.region or "όλη η Ελλάδα",
                "method": self.method, **({"notes": list(self.notes)} if self.notes else {})}


def _day(value: dt.date) -> str:
    return f"{value.day}/{value.month}/{value.year}"


def period_label(date_from: dt.date | None, date_to: dt.date | None) -> str:
    if date_from and date_to:
        return f"από {_day(date_from)} έως {_day(date_to)}"
    if date_from:
        return f"από {_day(date_from)}"
    if date_to:
        return f"έως {_day(date_to)}"
    return "όλο το ιστορικό"


def _date(value: Any) -> dt.date | None:
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


async def resolve_scope(
    context: Context,
    *,
    topic: str | None,
    date_from: Any = None,
    date_to: Any = None,
    region: str | None = None,
    whole_history: bool = False,
    buyer_id: str | None = None,
    profile_default: bool = True,
) -> Resolved:
    """The question's subject, period and region, else the profile's field and the page's filters.
    `profile_default=False`: no subject means every field (comparing two companies' whole work)."""
    notes: list[str] = []
    start, end = _date(date_from), _date(date_to)
    if whole_history:
        start = end = None
        period = period_label(None, None)
    elif start or end:
        period = period_label(start, end)
    else:
        start, end = context.page.date_from, context.page.date_to
        period = period_label(start, end) + (" (η περίοδος της σελίδας)" if start or end else "")
    nuts_code, region_name = resolve_region(context, region)
    if region and nuts_code is None:
        notes.append(f"Δεν αναγνωρίστηκε η περιοχή «{region}»· η απάντηση αφορά όλη την Ελλάδα.")
    wordings = [part.strip() for part in (topic or "").split("|") if part.strip()]
    if wordings:
        found = await topic_scope(context.conn, wordings[0], also=wordings[1:])
        if not found.cpv_codes and not found.title_pattern:
            raise ToolRefusal({"topic_not_understood": f"Το θέμα «{wordings[0]}» δεν έχει λέξεις που να "
                                                       "αναζητηθούν· ζήτα από τον χρήστη να το περιγράψει αλλιώς."})
        codes = ", ".join(code + (" (μόνο ο ίδιος)" if code in found.exact_codes else "") for code, _ in found.cpv_codes)
        scope = Scope(
            cpv_likes=tuple(found.cpv_likes),
            title_patterns=(found.title_pattern,) if found.title_pattern else (),
            title_prefilters=tuple(found.title_prefilters),
        )
        subject = f"«{found.topic}»"
        method = (
            f"Συμβάσεις με κωδικό CPV {codes} ή υποκατηγορία του, ή με τίτλο που περιέχει όλες τις λέξεις του θέματος."
            if codes
            else "Κανένας κωδικός CPV δεν περιγράφει το θέμα· μετρώνται συμβάσεις με τίτλο που περιέχει όλες τις λέξεις του."
        )
    elif not profile_default:
        scope = Scope()
        subject = "όλα τα αντικείμενα"
        method = "Όλοι οι διαγωνισμοί που κέρδισαν, σε κάθε αντικείμενο."
    else:
        prefixes = list(context.page.cpv_prefixes or context.workspace.cpv_prefixes)
        keywords = list(context.page.keywords or context.workspace.keywords)
        patterns = [pattern for value in keywords if (pattern := query_concept_pattern(value)) is not None]
        mode = str(context.page.taxonomy_match or "ANY").upper()
        likes = taxonomy_cpv_patterns(prefixes, match_mode=mode, has_keywords=bool(patterns))
        scope = Scope(cpv_likes=tuple(likes), title_patterns=tuple(patterns),
                      match_all=mode in {"ALL", "CPV_AND_KEYWORD"})
        if likes or patterns:
            described = ", ".join([f"CPV {prefix}" for prefix in prefixes] + [f"«{word}»" for word in keywords])
            subject = f"το αντικείμενο του προφίλ ({described})"
            method = "Συμβάσεις στο αντικείμενο του προφίλ της εταιρείας."
        else:
            subject = "όλες οι συμβάσεις"
            method = "Το προφίλ δεν έχει αντικείμενο: μετρώνται όλες οι συμβάσεις."
    municipality = context.page.municipality.strip() if context.page.municipality and not region else None
    scope = replace(
        scope, date_from=start, date_to=end, nuts_code=nuts_code,
        municipality_like=f"%{municipality}%" if municipality else None, buyer_id=buyer_id,
    )
    return Resolved(scope=scope, subject=subject, method=method, period=period,
                    region=region_name or (municipality or None), notes=tuple(notes))
