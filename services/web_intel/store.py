"""Database reads and idempotent writes for web intelligence."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from .facts import BuyerIndex
from .filings import Filing
from .media import FeedItem, MediaSource, Mention
from .names import Alias, company_aliases, unique_aliases
from .website import SiteCrawl, WebsiteTarget, website_candidates

# --- reference data ----------------------------------------------------------


async def load_postcode_nuts(conn: AsyncConnection) -> dict[str, str]:
    rows = await conn.execute(sa.text("SELECT postal_code, nuts_code FROM postal_code_nuts"))
    return {row.postal_code: row.nuts_code for row in rows}


async def load_buyer_index(conn: AsyncConnection) -> BuyerIndex:
    rows = await conn.execute(sa.text(
        """
        SELECT DISTINCT e.id, e.canonical_name
        FROM process_rollups r JOIN entities e ON e.id = r.buyer_entity_id
        """
    ))
    return BuyerIndex((row.id, row.canonical_name) for row in rows)


_WINNERS_CTE = """
    winners AS (
        SELECT supplier_id, count(*) AS wins
        FROM process_rollups, unnest(supplier_entity_ids) AS supplier_id
        GROUP BY 1
    )
"""


# --- websites ----------------------------------------------------------------


@dataclass(frozen=True)
class WebsiteCandidateSet:
    entity_id: uuid.UUID
    wins: int
    targets: list[WebsiteTarget]


async def website_targets(
    conn: AsyncConnection,
    *,
    limit: int,
    refresh_days: int = 30,
    entity_ids: Sequence[uuid.UUID] | None = None,
) -> list[WebsiteCandidateSet]:
    """Winning companies with a declared website or corporate e-mail, most
    wins first, skipping those crawled within `refresh_days`.

    The limit is applied after the free-mail and malformed addresses are
    dropped: companies with only a gmail address are never crawled, so a
    limit in SQL would let them take the first places on every run."""
    rows = (await conn.execute(sa.text(
        f"""
        WITH {_WINNERS_CTE}
        SELECT w.supplier_id, w.wins, e.canonical_name, c.official_name, c.trade_name, c.website, c.email,
               cw.url AS known_url, cw.discovered_from AS known_from,
               (SELECT i.value_normalized FROM entity_identifiers i
                 WHERE i.entity_id = w.supplier_id AND i.scheme = 'AFM' ORDER BY i.value_normalized LIMIT 1) AS afm
        FROM winners w
        JOIN entities e ON e.id = w.supplier_id
        LEFT JOIN entity_company_snapshots c ON c.entity_id = w.supplier_id AND c.is_current
        LEFT JOIN company_websites cw ON cw.entity_id = w.supplier_id
        WHERE (NULLIF(c.website, '') IS NOT NULL OR c.email LIKE '%@%' OR cw.url IS NOT NULL)
          AND (cw.last_crawled_at IS NULL OR cw.last_crawled_at < now() - make_interval(days => :refresh_days))
          AND (CAST(:ids AS uuid[]) IS NULL OR w.supplier_id = ANY(CAST(:ids AS uuid[])))
        ORDER BY w.wins DESC, e.canonical_name, w.supplier_id
        """
    ), {"refresh_days": refresh_days, "ids": list(entity_ids) if entity_ids else None})).all()
    result: list[WebsiteCandidateSet] = []
    for row in rows:
        names = (row.canonical_name, row.official_name, row.trade_name)
        pairs = website_candidates(row.website, row.email)
        if row.known_from == "MANUAL" and row.known_url:
            pairs = [(row.known_url, "MANUAL")]
        targets = [WebsiteTarget(row.supplier_id, url, how, row.afm, names) for url, how in pairs]
        if targets:
            result.append(WebsiteCandidateSet(row.supplier_id, row.wins, targets))
            if len(result) >= limit:
                break
    return result


_UPSERT_SITE = sa.text(
    """
    INSERT INTO company_websites (entity_id, url, final_url, discovered_from, verification, status,
                                  pages_crawled, last_crawled_at, last_error, updated_at)
    VALUES (:entity_id, :url, :final_url, :discovered_from, :verification, :status, :pages, now(), :error, now())
    ON CONFLICT (entity_id) DO UPDATE SET
        url = EXCLUDED.url, final_url = EXCLUDED.final_url, discovered_from = EXCLUDED.discovered_from,
        verification = EXCLUDED.verification, status = EXCLUDED.status, pages_crawled = EXCLUDED.pages_crawled,
        last_crawled_at = EXCLUDED.last_crawled_at, last_error = EXCLUDED.last_error, updated_at = now()
    """
)
_UPSERT_FACT = sa.text(
    """
    INSERT INTO company_web_facts (id, entity_id, fact_type, value, normalized_value, postal_code, nuts_code,
                                   related_entity_id, evidence_url, evidence_quote)
    VALUES (:id, :entity_id, :fact_type, :value, :normalized_value, :postal_code, :nuts_code,
            :related_entity_id, :evidence_url, :evidence_quote)
    ON CONFLICT (entity_id, fact_type, normalized_value) DO UPDATE SET
        value = EXCLUDED.value, postal_code = EXCLUDED.postal_code, nuts_code = EXCLUDED.nuts_code,
        related_entity_id = EXCLUDED.related_entity_id, evidence_url = EXCLUDED.evidence_url,
        evidence_quote = EXCLUDED.evidence_quote, last_seen_at = now(), is_current = TRUE
    """
)


async def save_site(conn: AsyncConnection, crawl: SiteCrawl) -> int:
    """Store the crawl outcome; facts no longer on a reachable site stop
    being current. Returns the number of facts written."""
    target = crawl.target
    await conn.execute(_UPSERT_SITE, {
        "entity_id": target.entity_id, "url": target.url, "final_url": crawl.final_url,
        "discovered_from": target.discovered_from, "verification": crawl.verification, "status": crawl.status,
        "pages": len(crawl.pages), "error": (crawl.error or "")[:500] or None,
    })
    if crawl.status != "OK":
        return 0
    for fact in crawl.facts:
        await conn.execute(_UPSERT_FACT, {
            "id": uuid.uuid4(), "entity_id": target.entity_id, "fact_type": fact.fact_type,
            "value": fact.value[:300], "normalized_value": fact.normalized_value[:300],
            "postal_code": fact.postal_code, "nuts_code": fact.nuts_code,
            "related_entity_id": fact.related_entity_id, "evidence_url": fact.evidence_url,
            "evidence_quote": (fact.evidence_quote or "")[:220] or None,
        })
    keys = [f"{fact.fact_type}\x1f{fact.normalized_value[:300]}" for fact in crawl.facts]
    await conn.execute(sa.text(
        """
        UPDATE company_web_facts SET is_current = FALSE
        WHERE entity_id = :entity_id AND is_current
          AND NOT (fact_type || chr(31) || normalized_value = ANY(CAST(:keys AS text[])))
        """
    ), {"entity_id": target.entity_id, "keys": keys})
    return len(crawl.facts)


# --- media -------------------------------------------------------------------


async def load_aliases(conn: AsyncConnection, entity_ids: Sequence[uuid.UUID] | None = None) -> list[Alias]:
    """Aliases of every winning company (or of `entity_ids`), unique across
    all winners so a name two companies share is never used."""
    rows = (await conn.execute(sa.text(
        f"""
        WITH {_WINNERS_CTE}
        SELECT w.supplier_id, e.canonical_name, c.trade_name, c.legal_form
        FROM winners w
        JOIN entities e ON e.id = w.supplier_id
        LEFT JOIN entity_company_snapshots c ON c.entity_id = w.supplier_id AND c.is_current
        """
    ))).all()
    aliases: list[Alias] = []
    for row in rows:
        aliases += company_aliases(
            row.supplier_id, registered_name=row.canonical_name, trade_name=row.trade_name, legal_form=row.legal_form,
        )
    aliases = unique_aliases(aliases)
    if entity_ids is not None:
        wanted = set(entity_ids)
        aliases = [alias for alias in aliases if alias.entity_id in wanted]
    return aliases


_UPSERT_ARTICLE = sa.text(
    """
    INSERT INTO media_articles (id, url, source_domain, scope, discovered_via, title, summary, published_at)
    VALUES (:id, :url, :domain, :scope, :via, :title, :summary, :published_at)
    ON CONFLICT (url) DO UPDATE SET
        title = EXCLUDED.title,
        summary = COALESCE(EXCLUDED.summary, media_articles.summary),
        published_at = COALESCE(media_articles.published_at, EXCLUDED.published_at)
    RETURNING id
    """
)
_UPSERT_MENTION = sa.text(
    """
    INSERT INTO media_mentions (id, article_id, entity_id, matched_name, snippet, category, confidence, region_nuts)
    VALUES (:id, :article_id, :entity_id, :matched_name, :snippet, :category, :confidence, :region_nuts)
    ON CONFLICT (article_id, entity_id) DO UPDATE SET
        matched_name = EXCLUDED.matched_name, snippet = EXCLUDED.snippet, category = EXCLUDED.category,
        confidence = GREATEST(media_mentions.confidence, EXCLUDED.confidence)
    """
)


async def save_article(conn: AsyncConnection, source: MediaSource, item: FeedItem, *, via: str) -> uuid.UUID:
    return (await conn.execute(_UPSERT_ARTICLE, {
        "id": uuid.uuid4(), "url": item.url[:1000], "domain": source.domain, "scope": source.scope, "via": via,
        "title": item.title[:500], "summary": item.summary or None, "published_at": item.published_at,
    })).scalar_one()


async def save_mentions(
    conn: AsyncConnection, article_id: uuid.UUID, mentions: Iterable[tuple[Mention, str]], *, region_nuts: str | None,
) -> int:
    """`mentions` pairs each match with its category."""
    count = 0
    for mention, category in mentions:
        await conn.execute(_UPSERT_MENTION, {
            "id": uuid.uuid4(), "article_id": article_id, "entity_id": mention.entity_id,
            "matched_name": mention.matched_name[:200], "snippet": mention.snippet, "category": category,
            "confidence": round(mention.confidence, 3), "region_nuts": region_nuts,
        })
        count += 1
    await conn.execute(sa.text("UPDATE media_articles SET matched_at = now() WHERE id = :id"), {"id": article_id})
    return count


@dataclass(frozen=True)
class SearchTarget:
    entity_id: uuid.UUID
    wins: int
    query: str
    aliases: list[Alias]


async def searched_recently(conn: AsyncConnection, *, refresh_days: int) -> set[tuple[uuid.UUID, str]]:
    rows = await conn.execute(sa.text(
        "SELECT entity_id, source_domain FROM media_searches WHERE searched_at >= now() - make_interval(days => :days)"
    ), {"days": refresh_days})
    return {(row.entity_id, row.source_domain) for row in rows}


async def top_winner_ids(conn: AsyncConnection, *, limit: int | None) -> list[tuple[uuid.UUID, int]]:
    """Winners, most wins first; `limit=None` returns all of them."""
    rows = await conn.execute(sa.text(
        f"WITH {_WINNERS_CTE} SELECT supplier_id, wins FROM winners ORDER BY wins DESC, supplier_id LIMIT :limit"
    ), {"limit": limit})
    return [(row.supplier_id, row.wins) for row in rows]


async def log_search(
    conn: AsyncConnection, *, entity_id: uuid.UUID, domain: str, query: str, results: int, mentions: int,
) -> None:
    await conn.execute(sa.text(
        """
        INSERT INTO media_searches (entity_id, source_domain, query, searched_at, results, mentions)
        VALUES (:entity_id, :domain, :query, now(), :results, :mentions)
        ON CONFLICT (entity_id, source_domain) DO UPDATE SET
            query = EXCLUDED.query, searched_at = now(), results = EXCLUDED.results, mentions = EXCLUDED.mentions
        """
    ), {"entity_id": entity_id, "domain": domain, "query": query, "results": results, "mentions": mentions})


# --- filings -----------------------------------------------------------------


async def filing_targets(conn: AsyncConnection, *, limit: int, refresh: bool = False) -> list[tuple[uuid.UUID, str]]:
    """(entity, ΓΕΜΗ number) for winning companies, most wins first; without
    `refresh`, only companies with no filings stored yet."""
    rows = await conn.execute(sa.text(
        f"""
        WITH {_WINNERS_CTE}
        SELECT DISTINCT ON (w.wins, w.supplier_id) w.supplier_id, i.value_normalized AS gemi_number, w.wins
        FROM winners w
        JOIN entity_identifiers i ON i.entity_id = w.supplier_id AND i.scheme = 'GEMI'
        WHERE :refresh OR NOT EXISTS (SELECT 1 FROM company_filings f WHERE f.entity_id = w.supplier_id)
        ORDER BY w.wins DESC, w.supplier_id, i.value_normalized
        LIMIT :limit
        """
    ), {"limit": limit, "refresh": refresh})
    return [(row.supplier_id, row.gemi_number) for row in rows]


async def reclassify_filings(conn: AsyncConnection) -> dict[str, int]:
    """Apply the current kind and fiscal-year rules to stored filings, from
    the subject, summary and dates kept when they were read. A summary is
    dropped when the new kind does not keep one (board filings name people)."""
    from .filings import FINANCIAL_STATEMENTS, SUMMARY_KINDS, classify, fiscal_year

    rows = (await conn.execute(sa.text(
        "SELECT id, kind, fiscal_year, subject, summary, decided_on, registered_on FROM company_filings"
    ))).all()
    counts = {"checked": len(rows), "kind_changed": 0, "year_changed": 0, "summary_dropped": 0}
    for row in rows:
        kind = classify(row.subject, row.summary)
        year = fiscal_year(row.summary, row.decided_on, row.registered_on) if kind == FINANCIAL_STATEMENTS else None
        summary = row.summary if kind in SUMMARY_KINDS else None
        if (kind, year, summary) == (row.kind, row.fiscal_year, row.summary):
            continue
        counts["kind_changed"] += kind != row.kind
        counts["year_changed"] += year != row.fiscal_year
        counts["summary_dropped"] += summary is None and row.summary is not None
        await conn.execute(sa.text(
            "UPDATE company_filings SET kind = :kind, fiscal_year = :year, summary = :summary WHERE id = :id"
        ), {"id": row.id, "kind": kind, "year": year, "summary": summary})
    return counts


async def save_filings(conn: AsyncConnection, entity_id: uuid.UUID, filings: Iterable[Filing]) -> int:
    count = 0
    for filing in filings:
        await conn.execute(sa.text(
            """
            INSERT INTO company_filings (id, entity_id, source, reference, kind, fiscal_year, subject, summary,
                                         decided_on, registered_on, document_url)
            VALUES (:id, :entity_id, 'GEMI', :reference, :kind, :fiscal_year, :subject, :summary,
                    :decided_on, :registered_on, :document_url)
            ON CONFLICT (entity_id, source, reference) DO UPDATE SET
                kind = EXCLUDED.kind, fiscal_year = EXCLUDED.fiscal_year, subject = EXCLUDED.subject,
                summary = EXCLUDED.summary, decided_on = EXCLUDED.decided_on,
                registered_on = EXCLUDED.registered_on, document_url = EXCLUDED.document_url
            """
        ), {"id": uuid.uuid4(), "entity_id": entity_id, **filing.__dict__})
        count += 1
    return count


# --- figures from filed financial statements -----------------------------------


async def own_companies(conn: AsyncConnection) -> list[tuple[uuid.UUID, str | None]]:
    """The workspaces' own companies (the ΑΦΜ in their profiles) with their ΓΕΜΗ number."""
    rows = await conn.execute(sa.text(
        """
        SELECT DISTINCT afm.entity_id,
               (SELECT gemi.value_normalized FROM entity_identifiers gemi
                 WHERE gemi.entity_id = afm.entity_id AND gemi.scheme = 'GEMI' AND gemi.is_current
                 ORDER BY gemi.value_normalized LIMIT 1) AS gemi_number
        FROM business_profiles profile
        JOIN entity_identifiers afm
          ON afm.scheme = 'AFM' AND afm.is_current AND afm.value_normalized = profile.company_afm
        WHERE profile.company_afm IS NOT NULL
        """
    ))
    return [(row.entity_id, row.gemi_number) for row in rows]


async def statement_due(conn: AsyncConnection, entity_id: uuid.UUID, *, today: date) -> bool:
    """Whether last year's financial statement may have been filed but is not
    listed: then the company's ΓΕΜΗ filings are worth listing again."""
    latest = (await conn.execute(sa.text(
        """
        SELECT MAX(fiscal_year) FROM company_filings
        WHERE entity_id = :entity_id AND kind = 'FINANCIAL_STATEMENTS'
        """
    ), {"entity_id": entity_id})).scalar()
    return latest is None or latest < today.year - 1


async def statements_to_read(conn: AsyncConnection, entity_id: uuid.UUID, *, latest: int) -> list[Any]:
    """The company's latest filed financial statements not read yet."""
    rows = await conn.execute(sa.text(
        """
        SELECT filing.reference, filing.fiscal_year, filing.document_url
        FROM company_filings filing
        WHERE filing.entity_id = :entity_id AND filing.kind = 'FINANCIAL_STATEMENTS'
          AND filing.fiscal_year IS NOT NULL AND filing.document_url IS NOT NULL
        ORDER BY filing.fiscal_year DESC, filing.registered_on DESC NULLS LAST
        LIMIT :latest
        """
    ), {"entity_id": entity_id, "latest": latest})
    read = set((await conn.execute(sa.text(
        "SELECT DISTINCT statement_year FROM company_financials WHERE entity_id = :entity_id"
    ), {"entity_id": entity_id})).scalars())
    return [row for row in rows if row.fiscal_year not in read]


async def save_financials(
    conn: AsyncConnection, entity_id: uuid.UUID, figures: Iterable[Any], *,
    filing_reference: str | None, document_url: str | None,
) -> int:
    """Stores each year's figures; a later statement replaces an earlier one's."""
    figures = list(figures)
    if not figures:
        return 0
    statement_year = max(year.fiscal_year for year in figures)
    count = 0
    for year in figures:
        result = await conn.execute(sa.text(
            """
            INSERT INTO company_financials (entity_id, fiscal_year, turnover, other_income, gross_profit,
                                            profit_before_tax, profit_after_tax, statement_year,
                                            filing_reference, document_url)
            VALUES (:entity_id, :fiscal_year, :turnover, :other_income, :gross_profit,
                    :profit_before_tax, :profit_after_tax, :statement_year, :filing_reference, :document_url)
            ON CONFLICT (entity_id, fiscal_year) DO UPDATE SET
                turnover = EXCLUDED.turnover, other_income = EXCLUDED.other_income,
                gross_profit = EXCLUDED.gross_profit, profit_before_tax = EXCLUDED.profit_before_tax,
                profit_after_tax = EXCLUDED.profit_after_tax, statement_year = EXCLUDED.statement_year,
                filing_reference = EXCLUDED.filing_reference, document_url = EXCLUDED.document_url,
                read_at = now()
            WHERE company_financials.statement_year <= EXCLUDED.statement_year
            """
        ), {
            "entity_id": entity_id, "fiscal_year": year.fiscal_year, "turnover": year.turnover,
            "other_income": year.other_income, "gross_profit": year.gross_profit,
            "profit_before_tax": year.profit_before_tax, "profit_after_tax": year.profit_after_tax,
            "statement_year": statement_year, "filing_reference": filing_reference, "document_url": document_url,
        })
        count += result.rowcount
    return count
