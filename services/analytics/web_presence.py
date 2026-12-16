"""What the web says about a competitor: own website, media, ΓΕΜΗ filings.

Read model over the web-intelligence tables (migration 65) for the bid
signals (R-04 offices on the company's own site, R-05 local media) and for
the company page. Website facts count only when the site is verified as the
company's: ΑΦΜ on the site, declared in ΓΕΜΗ, or the registered name on the
site. Media counts only articles published before `as_of`.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

VERIFIED = ("AFM_ON_SITE", "REGISTRY_DECLARED", "NAME_ON_SITE")
MEDIA_MIN_CONFIDENCE = 0.7


@dataclass(frozen=True)
class WebPresence:
    entity_id: uuid.UUID
    website: str | None = None
    website_verification: str | None = None
    office_nuts: tuple[str, ...] = ()           # NUTS-3 of offices listed on its own site
    certifications: tuple[str, ...] = ()
    references: tuple[uuid.UUID, ...] = ()      # buyers it names on its site
    media_mentions: int = 0
    media_in_region: int = 0                    # from a regional publisher of the tender's NUTS-2
    media_disputes: int = 0
    latest_media: date | None = None
    latest_financials_year: int | None = None

    def offices_in(self, nuts2: str | None) -> list[str]:
        return [code for code in self.office_nuts if nuts2 and code.startswith(nuts2)]


_SITES_SQL = sa.text(
    """
    SELECT entity_id, COALESCE(final_url, url) AS url, verification
    FROM company_websites
    WHERE entity_id = ANY(:ids) AND status = 'OK' AND verification = ANY(:verified)
    """
)
_FACTS_SQL = sa.text(
    """
    SELECT f.entity_id, f.fact_type, f.value, f.nuts_code, f.related_entity_id
    FROM company_web_facts f
    JOIN company_websites w ON w.entity_id = f.entity_id
    WHERE f.entity_id = ANY(:ids) AND f.is_current AND w.status = 'OK' AND w.verification = ANY(:verified)
      AND f.fact_type IN ('OFFICE', 'CERTIFICATION', 'REFERENCE')
    ORDER BY f.entity_id, f.fact_type, f.value
    """
)
_MEDIA_SQL = sa.text(
    """
    SELECT m.entity_id,
           count(*) AS mentions,
           count(*) FILTER (WHERE CAST(:nuts2 AS text) IS NOT NULL AND m.region_nuts = :nuts2) AS in_region,
           count(*) FILTER (WHERE m.category = 'DISPUTE') AS disputes,
           max(a.published_at)::date AS latest
    FROM media_mentions m JOIN media_articles a ON a.id = m.article_id
    WHERE m.entity_id = ANY(:ids) AND m.confidence >= :min_confidence
      AND (a.published_at IS NULL OR a.published_at < CAST(:as_of AS date))
    GROUP BY m.entity_id
    """
)
_FILINGS_SQL = sa.text(
    """
    SELECT entity_id, max(fiscal_year) AS latest_year
    FROM company_filings
    WHERE entity_id = ANY(:ids) AND kind = 'FINANCIAL_STATEMENTS'
    GROUP BY entity_id
    """
)


async def load_web_presence(
    conn: AsyncConnection, ids: Sequence[uuid.UUID], *, nuts2: str | None, as_of: date,
) -> dict[uuid.UUID, WebPresence]:
    ids = list(ids)
    if not ids:
        return {}
    params = {"ids": ids, "verified": list(VERIFIED)}
    sites = {row.entity_id: row for row in await conn.execute(_SITES_SQL, params)}
    facts: dict[uuid.UUID, dict[str, list[Any]]] = {}
    for row in await conn.execute(_FACTS_SQL, params):
        bucket = facts.setdefault(row.entity_id, {"OFFICE": [], "CERTIFICATION": [], "REFERENCE": []})
        if row.fact_type == "OFFICE" and row.nuts_code:
            bucket["OFFICE"].append(row.nuts_code)
        elif row.fact_type == "CERTIFICATION":
            bucket["CERTIFICATION"].append(row.value)
        elif row.fact_type == "REFERENCE" and row.related_entity_id:
            bucket["REFERENCE"].append(row.related_entity_id)
    media = {row.entity_id: row for row in await conn.execute(_MEDIA_SQL, {
        "ids": ids, "nuts2": nuts2, "as_of": as_of, "min_confidence": MEDIA_MIN_CONFIDENCE})}
    filings = {row.entity_id: row.latest_year for row in await conn.execute(_FILINGS_SQL, {"ids": ids})}
    result: dict[uuid.UUID, WebPresence] = {}
    for entity_id in ids:
        site, bucket, press = sites.get(entity_id), facts.get(entity_id, {}), media.get(entity_id)
        result[entity_id] = WebPresence(
            entity_id=entity_id,
            website=site.url if site else None,
            website_verification=site.verification if site else None,
            office_nuts=tuple(dict.fromkeys(bucket.get("OFFICE", []))),
            certifications=tuple(dict.fromkeys(bucket.get("CERTIFICATION", []))),
            references=tuple(dict.fromkeys(bucket.get("REFERENCE", []))),
            media_mentions=press.mentions if press else 0,
            media_in_region=press.in_region if press else 0,
            media_disputes=press.disputes if press else 0,
            latest_media=press.latest if press else None,
            latest_financials_year=filings.get(entity_id),
        )
    return result


# --- company page ------------------------------------------------------------------


@dataclass
class CompanyWebIntel:
    entity_id: uuid.UUID
    website: dict[str, Any] | None = None
    facts: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    media: list[dict[str, Any]] = field(default_factory=list)
    media_total: int = 0
    filings: list[dict[str, Any]] = field(default_factory=list)
    financial_years: list[int] = field(default_factory=list)


async def company_web_intel(conn: AsyncConnection, entity_id: uuid.UUID, *, media_limit: int = 20) -> CompanyWebIntel:
    intel = CompanyWebIntel(entity_id)
    site = (await conn.execute(sa.text(
        """
        SELECT url, final_url, discovered_from, verification, status, pages_crawled, last_crawled_at
        FROM company_websites WHERE entity_id = :id
        """
    ), {"id": entity_id})).mappings().first()
    if site:
        intel.website = dict(site)
        intel.website["verified"] = site["verification"] in VERIFIED
    rows = (await conn.execute(sa.text(
        """
        SELECT f.fact_type, f.value, f.postal_code, f.nuts_code, f.evidence_url, f.evidence_quote,
               f.related_entity_id, e.canonical_name AS related_name, f.last_seen_at
        FROM company_web_facts f LEFT JOIN entities e ON e.id = f.related_entity_id
        WHERE f.entity_id = :id AND f.is_current
        ORDER BY f.fact_type, f.value
        """
    ), {"id": entity_id})).mappings().all()
    for row in rows:
        intel.facts.setdefault(row["fact_type"], []).append(dict(row))
    intel.media = [dict(row) for row in (await conn.execute(sa.text(
        """
        SELECT a.url, a.title, a.source_domain, a.scope, a.published_at, m.category, m.snippet,
               m.matched_name, m.confidence
        FROM media_mentions m JOIN media_articles a ON a.id = m.article_id
        WHERE m.entity_id = :id AND m.confidence >= :min_confidence
        ORDER BY a.published_at DESC NULLS LAST
        LIMIT :limit
        """
    ), {"id": entity_id, "limit": media_limit, "min_confidence": MEDIA_MIN_CONFIDENCE})).mappings().all()]
    intel.media_total = (await conn.execute(sa.text(
        "SELECT count(*) FROM media_mentions WHERE entity_id = :id AND confidence >= :min_confidence"
    ), {"id": entity_id, "min_confidence": MEDIA_MIN_CONFIDENCE})).scalar_one()
    intel.filings = [dict(row) for row in (await conn.execute(sa.text(
        """
        SELECT reference, kind, fiscal_year, subject, summary, decided_on, registered_on, document_url
        FROM company_filings WHERE entity_id = :id
        ORDER BY registered_on DESC NULLS LAST, reference DESC
        LIMIT 30
        """
    ), {"id": entity_id})).mappings().all()]
    intel.financial_years = [row.fiscal_year for row in (await conn.execute(sa.text(
        """
        SELECT DISTINCT fiscal_year FROM company_filings
        WHERE entity_id = :id AND kind = 'FINANCIAL_STATEMENTS' AND fiscal_year IS NOT NULL
        ORDER BY fiscal_year DESC
        """
    ), {"id": entity_id}))]
    return intel
