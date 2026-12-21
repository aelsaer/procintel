"""Web intelligence crawls: competitor websites, publisher media, ΓΕΜΗ filings.

    python -m services.web_intel.cli websites --limit 50
    python -m services.web_intel.cli feeds
    python -m services.web_intel.cli media-search --limit 50
    python -m services.web_intel.cli filings --limit 50     # needs GEMI_API_KEY
    python -m services.web_intel.cli reclassify-filings     # re-apply kind/year rules to stored filings

Each company (or article) is written in its own short transaction, so a run
can be stopped and started again; finished work is skipped by the refresh
windows. All fetching goes through `PoliteFetcher` (robots.txt, per-site
delay, public addresses only, size cap).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import uuid
from collections import Counter
from collections.abc import Sequence
from datetime import date
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from . import store
from .fetch import DEFAULT_MIN_DELAY_SECONDS, PoliteFetcher
from .html_extract import parse_html
from .media import MEDIA_SOURCES, FeedItem, MediaSource, MentionMatcher, best_search_query, categorize, parse_feed
from .website import crawl_site


def _to_asyncpg_url(database_url: str) -> str:
    if database_url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + database_url[len("postgresql://"):]
    return database_url


SEARCH_TIMEOUT_SECONDS = 60.0  # publisher site search can be slow (ertnews often > 20 s)


def _log(message: str) -> None:
    print(message, flush=True)


# --- websites ----------------------------------------------------------------


async def run_websites(engine: AsyncEngine, fetcher: PoliteFetcher, args: argparse.Namespace) -> Counter[str]:
    async with engine.connect() as conn:
        postcodes = await store.load_postcode_nuts(conn)
        buyers = await store.load_buyer_index(conn)
        candidates = await store.website_targets(
            conn, limit=args.limit, refresh_days=args.refresh_days, entity_ids=args.entity_id,
        )
    _log(f"websites: {len(candidates)} companies to read")
    totals: Counter[str] = Counter()
    semaphore = asyncio.Semaphore(args.concurrency)

    async def one(candidate: store.WebsiteCandidateSet) -> None:
        async with semaphore:
            crawl = None
            for target in candidate.targets:
                crawl = await crawl_site(fetcher, target, postcode_nuts=postcodes, buyers=buyers, max_pages=args.max_pages)
                if crawl.status == "OK":
                    break
            assert crawl is not None
            async with engine.begin() as conn:
                facts = await store.save_site(conn, crawl)
            totals[crawl.status] += 1
            totals["facts"] += facts
            kinds = Counter(fact.fact_type for fact in crawl.facts)
            _log(f"  {crawl.target.url} -> {crawl.status} {crawl.verification} pages={len(crawl.pages)} "
                 f"facts={dict(kinds)}" + (f" ({crawl.error})" if crawl.error else ""))

    await asyncio.gather(*(one(candidate) for candidate in candidates))
    return totals


# --- feeds -------------------------------------------------------------------


async def _article_text(fetcher: PoliteFetcher, url: str) -> str | None:
    result = await fetcher.get(url)
    if not result.ok or not result.is_html:
        return None
    page = parse_html(result.text(), result.final_url)
    return page.main_text or None  # without an <article>/<main> body, menus would add false matches


async def _known_urls(engine: AsyncEngine, urls: Sequence[str]) -> set[str]:
    if not urls:
        return set()
    async with engine.connect() as conn:
        rows = await conn.execute(sa.text("SELECT url FROM media_articles WHERE url = ANY(:urls)"), {"urls": list(urls)})
        return {row.url for row in rows}


async def _store_item(
    engine: AsyncEngine, source: MediaSource, item: FeedItem, text: str, matcher: MentionMatcher, *, via: str,
) -> int:
    mentions = matcher.find(f"{item.title}\n{text}")
    async with engine.begin() as conn:
        article_id = await store.save_article(conn, source, item, via=via)
        return await store.save_mentions(conn, article_id, _categorised(item, mentions), region_nuts=source.region_nuts)


def _categorised(item: FeedItem, mentions: list) -> list:
    return [(mention, categorize(item.title, mention.snippet)) for mention in mentions]


async def run_feeds(engine: AsyncEngine, fetcher: PoliteFetcher, args: argparse.Namespace) -> Counter[str]:
    async with engine.connect() as conn:
        matcher = MentionMatcher(await store.load_aliases(conn))
    totals: Counter[str] = Counter()
    sources = [s for s in MEDIA_SOURCES if not args.source or s.domain in args.source]

    async def one(source: MediaSource) -> None:
        result = await fetcher.get(source.feed_url)
        if not result.ok:
            _log(f"  {source.domain}: feed not read ({result.outcome} {result.status_code or ''})")
            totals["feed_errors"] += 1
            return
        try:
            items = parse_feed(result.body)
        except ValueError as exc:
            _log(f"  {source.domain}: {exc}")
            totals["feed_errors"] += 1
            return
        known = await _known_urls(engine, [item.url for item in items])
        reads = 0
        new = mentions = 0
        for item in items:
            if item.url in known:
                continue
            text = item.content
            has_body = len(item.content) > len(item.summary) + 200
            if not has_body and args.read_articles and reads < args.max_article_reads:
                reads += 1
                body = await _article_text(fetcher, item.url)
                if body:
                    text = f"{item.summary}\n{body}"
            mentions += await _store_item(engine, source, item, text, matcher, via="FEED")
            new += 1
        totals["articles"] += new
        totals["mentions"] += mentions
        _log(f"  {source.domain}: {len(items)} items, {new} new, {reads} article pages read, {mentions} mentions")

    await asyncio.gather(*(one(source) for source in sources))
    return totals


# --- targeted publisher search ----------------------------------------------------


def choose_search_targets(
    winners: Sequence[tuple[uuid.UUID, int]],
    aliases: Sequence,
    recent: set[tuple[uuid.UUID, str]],
    *,
    limit: int,
    explicit: bool = False,
) -> list[store.SearchTarget]:
    """The next `limit` winners to search, most wins first.

    A company searched at any publisher within the refresh window waits for
    the next window (publishers that failed are retried then); companies
    without a usable name are passed over. Both would otherwise take the
    first places on every run and the search would never move down the
    list. Companies named explicitly are searched regardless."""
    searched = {entity_id for entity_id, _ in recent}
    by_entity: dict[uuid.UUID, list] = {}
    for alias in aliases:
        by_entity.setdefault(alias.entity_id, []).append(alias)
    targets: list[store.SearchTarget] = []
    for entity_id, wins in winners:
        if not explicit and entity_id in searched:
            continue
        own = by_entity.get(entity_id)
        query = best_search_query(own or [])
        if own and query:
            targets.append(store.SearchTarget(entity_id, wins, query, own))
        if len(targets) >= limit:
            break
    return targets


async def run_media_search(engine: AsyncEngine, fetcher: PoliteFetcher, args: argparse.Namespace) -> Counter[str]:
    async with engine.connect() as conn:
        if args.entity_id:
            winners = [(entity_id, 0) for entity_id in args.entity_id]
        else:
            winners = await store.top_winner_ids(conn, limit=None)
        aliases = await store.load_aliases(conn, [entity_id for entity_id, _ in winners])
        recent = await store.searched_recently(conn, refresh_days=args.refresh_days)
    targets = choose_search_targets(winners, aliases, recent, limit=args.limit, explicit=bool(args.entity_id))
    sources = [s for s in MEDIA_SOURCES if s.search and (not args.source or s.domain in args.source)]
    _log(f"media-search: {len(targets)} companies × {len(sources)} publishers")
    totals: Counter[str] = Counter()

    async def per_source(source: MediaSource) -> None:
        for target in targets:
            if (target.entity_id, source.domain) in recent:
                continue
            result = await fetcher.get(source.search_url(target.query), timeout=SEARCH_TIMEOUT_SECONDS)
            if not result.ok:
                totals[f"search_{result.outcome.lower()}"] += 1
                continue
            try:
                items = parse_feed(result.body)[: args.per_source]
            except ValueError:
                totals["search_not_feed"] += 1
                continue
            matcher = MentionMatcher(target.aliases)
            found = reads = 0
            for item in items:
                text = item.content
                mentions = matcher.find(f"{item.title}\n{text}")
                if not mentions and reads < args.max_article_reads:
                    reads += 1
                    body = await _article_text(fetcher, item.url)
                    if body:
                        text = f"{item.summary}\n{body}"
                        mentions = matcher.find(f"{item.title}\n{text}")
                if not mentions:
                    continue  # the publisher's search hit a substring or another sense of the word
                async with engine.begin() as conn:
                    article_id = await store.save_article(conn, source, item, via="SEARCH")
                    found += await store.save_mentions(
                        conn, article_id, _categorised(item, mentions), region_nuts=source.region_nuts)
            async with engine.begin() as conn:
                await store.log_search(conn, entity_id=target.entity_id, domain=source.domain, query=target.query,
                                       results=len(items), mentions=found)
            totals["searches"] += 1
            totals["mentions"] += found
            if found:
                _log(f"  {source.domain} «{target.query}»: {len(items)} results, {found} confirmed")

    await asyncio.gather(*(per_source(source) for source in sources))
    return totals


# --- ΓΕΜΗ filings -------------------------------------------------------------


async def run_filings(engine: AsyncEngine, args: argparse.Namespace) -> Counter[str]:
    from services.ingestion.connectors.gemi.client import CompanyNotFoundError, GemiClient
    from services.ingestion.connectors.gemi.config import GemiConnectorConfig

    from .filings import parse_filings

    async with engine.connect() as conn:
        targets = await store.filing_targets(conn, limit=args.limit, refresh=args.refresh)
    _log(f"filings: {len(targets)} companies (ΓΕΜΗ allows 8 requests a minute)")
    totals: Counter[str] = Counter()
    client = GemiClient(GemiConnectorConfig.from_env())
    try:
        for entity_id, gemi_number in targets:
            try:
                response = await client.get_company_documents(gemi_number)
            except CompanyNotFoundError:
                totals["not_found"] += 1
                continue
            filings = parse_filings(response.body)
            async with engine.begin() as conn:
                totals["filings"] += await store.save_filings(conn, entity_id, filings)
            totals["companies"] += 1
            kinds = Counter(filing.kind for filing in filings)
            _log(f"  ΓΕΜΗ {gemi_number}: {len(filings)} filings {dict(kinds)}")
    finally:
        await client.aclose()
    return totals


# --- figures from financial statements -------------------------------------------


async def run_financials(engine: AsyncEngine, args: argparse.Namespace, client: Any = None) -> Counter[str]:
    """Reads the latest filed statements of the workspaces' own companies (or
    the companies given), listing their ΓΕΜΗ filings first when none are stored."""
    from services.ingestion.connectors.gemi.client import CompanyNotFoundError, GemiClient
    from services.ingestion.connectors.gemi.config import GemiConnectorConfig

    from .filings import parse_filings
    from .financials import read_statement

    async with engine.connect() as conn:
        targets = await store.own_companies(conn)
        if args.entity_id:
            gemi = dict((await conn.execute(sa.text(
                "SELECT entity_id, value_normalized FROM entity_identifiers "
                "WHERE entity_id = ANY(:ids) AND scheme = 'GEMI' AND is_current"
            ), {"ids": args.entity_id})).all())
            targets = [(entity_id, gemi.get(entity_id)) for entity_id in args.entity_id]
    totals: Counter[str] = Counter()
    owned = client is None
    client = client or GemiClient(GemiConnectorConfig.from_env())
    try:
        for entity_id, gemi_number in targets:
            async with engine.connect() as conn:
                listed = (await conn.execute(sa.text(
                    "SELECT EXISTS (SELECT 1 FROM company_filings WHERE entity_id = :id)"
                ), {"id": entity_id})).scalar()
                due = getattr(args, "refresh_when_due", False) and await store.statement_due(
                    conn, entity_id, today=date.today())
            if not listed or args.refresh or due:
                if not gemi_number:
                    totals["no_gemi_number"] += 1
                    continue
                try:
                    response = await client.get_company_documents(gemi_number)
                except CompanyNotFoundError:
                    totals["not_found"] += 1
                    continue
                async with engine.begin() as conn:
                    totals["filings"] += await store.save_filings(conn, entity_id, parse_filings(response.body))
            async with engine.connect() as conn:
                statements = await store.statements_to_read(conn, entity_id, latest=args.statements)
            for statement in statements:
                figures = read_statement(await client.download_document(statement.document_url))
                if not figures:
                    totals["statements_unreadable"] += 1  # scanned, or not in the usual layout
                    _log(f"  {entity_id} {statement.fiscal_year}: no figures read")
                    continue
                async with engine.begin() as conn:
                    totals["years_saved"] += await store.save_financials(
                        conn, entity_id, figures, filing_reference=statement.reference,
                        document_url=statement.document_url,
                    )
                totals["statements_read"] += 1
                _log(f"  {entity_id} {statement.fiscal_year}: " + ", ".join(
                    f"{year.fiscal_year} turnover {year.turnover}" for year in figures))
    finally:
        if owned:
            await client.aclose()
    return totals


# --- entry point ---------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--min-delay", type=float, default=DEFAULT_MIN_DELAY_SECONDS,
                        help="seconds between requests to the same site (robots Crawl-delay wins if longer)")
    commands = parser.add_subparsers(dest="command", required=True)

    websites = commands.add_parser("websites", help="read competitor websites")
    websites.add_argument("--limit", type=int, default=50)
    websites.add_argument("--max-pages", type=int, default=8)
    websites.add_argument("--refresh-days", type=int, default=30)
    websites.add_argument("--concurrency", type=int, default=4, help="sites read at the same time (different hosts)")
    websites.add_argument("--entity-id", type=uuid.UUID, action="append")

    feeds = commands.add_parser("feeds", help="read publisher feeds and match companies")
    feeds.add_argument("--source", action="append", help="limit to these publisher domains")
    feeds.add_argument("--no-read-articles", dest="read_articles", action="store_false",
                       help="match on the feed text only")
    feeds.add_argument("--max-article-reads", type=int, default=40, help="article pages per publisher per run")

    search = commands.add_parser("media-search", help="search publishers for each winning company")
    search.add_argument("--limit", type=int, default=50)
    search.add_argument("--refresh-days", type=int, default=30)
    search.add_argument("--per-source", type=int, default=20, help="results kept per company and publisher")
    search.add_argument("--max-article-reads", type=int, default=3,
                        help="article pages read to confirm a result whose feed text lacks the name")
    search.add_argument("--source", action="append")
    search.add_argument("--entity-id", type=uuid.UUID, action="append")

    filings = commands.add_parser("filings", help="list ΓΕΜΗ filings of winning companies")
    filings.add_argument("--limit", type=int, default=50)
    filings.add_argument("--refresh", action="store_true")

    commands.add_parser("reclassify-filings", help="re-apply the kind and fiscal-year rules to stored filings")

    financials = commands.add_parser(
        "financials", help="read turnover and profit from the latest filed statements of the own companies")
    financials.add_argument("--entity-id", type=uuid.UUID, action="append", help="these companies instead")
    financials.add_argument("--statements", type=int, default=2,
                            help="latest statements per company (each gives two years)")
    financials.add_argument("--refresh", action="store_true", help="list the ΓΕΜΗ filings again first")
    financials.add_argument("--refresh-when-due", action="store_true",
                            help="list the ΓΕΜΗ filings again for a company whose last year's statement "
                                 "is not stored yet (the daily run)")
    return parser


async def _main(args: argparse.Namespace) -> Counter[str]:
    engine = create_async_engine(_to_asyncpg_url(args.database_url), pool_size=8)
    try:
        if args.command == "filings":
            return await run_filings(engine, args)
        if args.command == "financials":
            return await run_financials(engine, args)
        if args.command == "reclassify-filings":
            async with engine.begin() as conn:
                return Counter(await store.reclassify_filings(conn))
        async with PoliteFetcher(min_delay_seconds=args.min_delay) as fetcher:
            if args.command == "websites":
                return await run_websites(engine, fetcher, args)
            if args.command == "feeds":
                return await run_feeds(engine, fetcher, args)
            return await run_media_search(engine, fetcher, args)
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("--database-url or $DATABASE_URL is required")
    if args.min_delay < 1:
        parser.error("--min-delay must be at least 1 second")
    totals = asyncio.run(_main(args))
    _log("done: " + ", ".join(f"{key}={value}" for key, value in sorted(totals.items())))


if __name__ == "__main__":
    main()
