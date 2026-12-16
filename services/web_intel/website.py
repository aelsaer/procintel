"""Find and read a competitor's own website.

Discovery order: the website declared in ΓΕΜΗ, then the domain of a
corporate (non-free-mail) ΓΕΜΗ e-mail. A site is read politely: the home
page plus at most `max_pages - 1` same-site pages chosen by keyword (about,
services, projects/clients, certifications, contact).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit

from services.analytics.bid_signals import clean_website

from . import facts as F
from .fetch import BLOCKED_ADDRESS, OK, ROBOTS_DISALLOWED, TOO_LARGE, PoliteFetcher, registrable_host
from .html_extract import Page, parse_html
from .text import fold

GEMI_WEBSITE = "GEMI_WEBSITE"
GEMI_EMAIL_DOMAIN = "GEMI_EMAIL_DOMAIN"
MANUAL = "MANUAL"

FREE_MAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "yahoo.gr", "yahoo.com", "yahoo.co.uk", "hotmail.com", "hotmail.gr",
    "outlook.com", "outlook.com.gr", "live.com", "msn.com", "icloud.com", "me.com", "aol.com", "otenet.gr",
    "hol.gr", "forthnet.gr", "windowslive.com", "mail.gr", "in.gr", "freemail.gr", "gmx.com", "gmx.net",
    "protonmail.com", "proton.me", "yandex.com", "zoho.com", "fmail.com", "tee.gr", "vodafone.net.gr",
    "cosmotemail.gr", "wind.gr", "panafonet.gr", "ath.forthnet.gr", "her.forthnet.gr",
})
_DOMAIN = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")

PAGE_KINDS: dict[str, tuple[str, ...]] = {
    kind: tuple(fold(key).replace(" ", "") for key in keys)
    for kind, keys in {
        "references": ("έργα", "έργο", "projects", "references", "πελάτες", "clients", "portfolio", "συνεργασίες",
                       "αναφορές", "customers", "πεπραγμένα", "erga", "pelates"),
        "certifications": ("πιστοποίηση", "πιστοποιήσεις", "certific", "iso", "ποιότητα", "quality", "pistopoi"),
        "services": ("υπηρεσίες", "services", "προϊόντα", "products", "δραστηριότητ", "activities", "solutions",
                     "λύσεις", "τομείς", "ypiresies", "yphresies", "proionta", "drastiriotit"),
        "about": ("εταιρεία", "εταιρία", "about", "profile", "ποιοι είμαστε", "ταυτότητα", "company", "who we are",
                  "σχετικά", "ιστορία", "history", "etaireia", "etairia", "poioi"),
        "contact": ("επικοινωνία", "contact", "καταστήματα", "stores", "γραφεία", "offices", "locations",
                    "branches", "υποκαταστήματα", "epikoinonia", "katastimata"),
    }.items()
}
_PLATFORM_HOSTS = frozenset({"facebook.com", "instagram.com", "linkedin.com", "youtube.com", "x.com", "twitter.com",
                             "google.com", "sites.google.com", "wixsite.com", "blogspot.com"})
_SKIP_EXTENSIONS = (".pdf", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".zip", ".rar", ".doc", ".docx",
                    ".xls", ".xlsx", ".ppt", ".pptx", ".mp4", ".mp3", ".avi", ".xml", ".rss", ".css", ".js")


@dataclass(frozen=True)
class WebsiteTarget:
    entity_id: object
    url: str
    discovered_from: str
    afm: str | None = None
    names: tuple[str | None, ...] = ()


@dataclass
class SiteCrawl:
    target: WebsiteTarget
    status: str
    final_url: str | None = None
    verification: str = F.UNVERIFIED
    pages: list[Page] = field(default_factory=list)
    facts: list[F.WebFact] = field(default_factory=list)
    error: str | None = None


def website_candidates(website: str | None, email: str | None) -> list[tuple[str, str]]:
    """(url, how found) pairs, best first."""
    found: list[tuple[str, str]] = []
    url = clean_website(website)
    if url and _DOMAIN.match((urlsplit(url).hostname or "").lower()):
        found.append((url, GEMI_WEBSITE))
    if email and "@" in email:
        domain = email.strip().rsplit("@", 1)[1].strip().lower().rstrip(".")
        domain = domain.split()[0].split(",")[0].split(";")[0] if domain else ""
        if domain and _DOMAIN.match(domain) and domain not in FREE_MAIL_DOMAINS:
            if not any(registrable_host(existing) == domain.removeprefix("www.") for existing, _ in found):
                found.append((f"https://{domain}", GEMI_EMAIL_DOMAIN))
    return found


def page_kind(url: str, anchor: str) -> str | None:
    haystack = fold(f"{unquote(urlsplit(url).path)} {anchor}").replace(" ", "")
    for kind, keys in PAGE_KINDS.items():
        if any(key in haystack for key in keys):
            return kind
    return None


def choose_pages(home: Page, site_host: str, *, limit: int) -> list[tuple[str, str]]:
    """Same-site pages worth reading, one or two per kind, in priority order."""
    per_kind: dict[str, list[str]] = {kind: [] for kind in PAGE_KINDS}
    seen: set[str] = {home.url.rstrip("/")}
    for href, anchor in home.links:
        if registrable_host(href) != site_host:
            continue
        path = urlsplit(href).path.lower()
        if path.endswith(_SKIP_EXTENSIONS) or "wp-content" in path or "/tag/" in path or "/feed" in path:
            continue
        key = href.split("?")[0].rstrip("/")
        if key in seen:
            continue
        kind = page_kind(href, anchor)
        if kind is None:
            continue
        seen.add(key)
        per_kind[kind].append(href)
    chosen: list[tuple[str, str]] = []
    for round_ in range(2):
        for kind in PAGE_KINDS:
            if len(per_kind[kind]) > round_ and len(chosen) < limit:
                chosen.append((per_kind[kind][round_], kind))
    return chosen


def extract_facts(
    page: Page, kind: str, *, postcode_nuts: Mapping[str, str], buyers: F.BuyerIndex,
) -> list[F.WebFact]:
    found = F.certifications(page) + F.social_profiles(page)
    if kind != "references":
        found += F.offices(page, postcode_nuts)
    if kind != "contact":
        found += F.references(page, buyers)
    if kind == "services":
        found += F.services(page)
    return found


MAX_FACTS_PER_TYPE = {F.SERVICE: 15, F.OFFICE: 25, F.REFERENCE: 40, F.SOCIAL_PROFILE: 8, F.CERTIFICATION: 20}


def merge_facts(items: list[F.WebFact]) -> list[F.WebFact]:
    merged: dict[tuple[str, str], F.WebFact] = {}
    per_type: dict[str, int] = {}
    for fact in items:
        key = (fact.fact_type, fact.normalized_value)
        if key in merged or per_type.get(fact.fact_type, 0) >= MAX_FACTS_PER_TYPE.get(fact.fact_type, 20):
            continue
        merged[key] = fact
        per_type[fact.fact_type] = per_type.get(fact.fact_type, 0) + 1
    return list(merged.values())


async def crawl_site(
    fetcher: PoliteFetcher,
    target: WebsiteTarget,
    *,
    postcode_nuts: Mapping[str, str],
    buyers: F.BuyerIndex,
    max_pages: int = 8,
) -> SiteCrawl:
    home = await fetcher.get(target.url)
    if not home.ok and target.url.startswith("https://"):
        fallback = await fetcher.get("http://" + target.url.removeprefix("https://"))
        if fallback.ok or home.outcome not in {ROBOTS_DISALLOWED, BLOCKED_ADDRESS}:
            home = fallback
    if home.outcome == ROBOTS_DISALLOWED:
        return SiteCrawl(target, "ROBOTS_DISALLOWED", home.final_url)
    if home.outcome == BLOCKED_ADDRESS:
        return SiteCrawl(target, "BLOCKED_ADDRESS", home.final_url, error=home.error)
    if home.outcome == TOO_LARGE:
        return SiteCrawl(target, "ERROR", home.final_url, error="home page larger than the size limit")
    if home.outcome != OK:
        return SiteCrawl(target, "UNREACHABLE", home.final_url, error=home.error or f"HTTP {home.status_code}")
    if not home.is_html:
        return SiteCrawl(target, "NOT_HTML", home.final_url, error=home.content_type)

    site_host = registrable_host(home.final_url)
    if site_host in _PLATFORM_HOSTS or any(site_host.endswith("." + host) for host in _PLATFORM_HOSTS):
        return SiteCrawl(target, "UNREACHABLE", home.final_url, error=f"redirects to {site_host}, not a company site")
    home_page = parse_html(home.text(), home.final_url)
    pages = [home_page]
    found = extract_facts(home_page, "home", postcode_nuts=postcode_nuts, buyers=buyers)
    for url, kind in choose_pages(home_page, site_host, limit=max_pages - 1):
        result = await fetcher.get(url)
        if not result.ok or not result.is_html or registrable_host(result.final_url) != site_host:
            continue
        page = parse_html(result.text(), result.final_url)
        pages.append(page)
        found += extract_facts(page, kind, postcode_nuts=postcode_nuts, buyers=buyers)

    verification = F.verify_site(
        pages, afm=target.afm, names=target.names, registry_declared=target.discovered_from == GEMI_WEBSITE,
    )
    return SiteCrawl(target, "OK", home.final_url, verification, pages, merge_facts(found))
