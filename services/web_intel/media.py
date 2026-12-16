"""News about competitors from Greek publishers.

Two ways in, both through the publisher's own RSS and allowed by its
robots.txt:

* the latest-items feed of each source, read regularly and matched against
  every winning company;
* for publishers whose site search has an RSS output, a targeted search per
  company, which reaches years back.

Kept per article: title, link, date, the publisher's own feed summary
(trimmed) and, per matched company, a snippet of at most 300 characters
around the name. Article bodies are read only to confirm a match and are
never stored. Matching is about companies, never people, and categories
describe what happened (award, project, dispute, corporate news), never a
political stance.
"""

from __future__ import annotations

import email.utils
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote, urlsplit

from defusedxml import ElementTree as ET

from .fetch import origin_of
from .html_extract import parse_html
from .names import FOREIGN_FORMS, TEXT_LEGAL_MARKERS, Alias, join_spelled_letters
from .text import fold, folded_index, snippet

CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}encoded"
ATOM_NS = "{http://www.w3.org/2005/Atom}"
SUMMARY_LIMIT = 600
SNIPPET_WIDTH = 300

NATIONAL = "NATIONAL"
SECTOR = "SECTOR"


@dataclass(frozen=True)
class MediaSource:
    domain: str
    feed_url: str
    scope: str            # NATIONAL, SECTOR or the NUTS-2 code it covers
    search: bool = False  # site search answers with RSS (?s=…&feed=rss2)
    label: str = ""

    def search_url(self, query: str) -> str:
        return f"{origin_of(self.feed_url)}/?s={quote(query)}&feed=rss2"

    @property
    def region_nuts(self) -> str | None:
        return self.scope if self.scope.startswith("EL") else None


# Verified on 1 December 2026: robots.txt allows the feed (and search) for
# our user agent and the feed parses. Re-check before adding a source.
MEDIA_SOURCES: tuple[MediaSource, ...] = (
    MediaSource("ertnews.gr", "https://www.ertnews.gr/feed/", NATIONAL, True, "ΕΡΤnews"),
    MediaSource("naftemporiki.gr", "https://www.naftemporiki.gr/feed/", NATIONAL, True, "Ναυτεμπορική"),
    MediaSource("ypodomes.com", "https://ypodomes.com/feed/", SECTOR, True, "Υποδομές"),
    MediaSource("aftodioikisi.gr", "https://www.aftodioikisi.gr/feed/", SECTOR, False, "Αυτοδιοίκηση"),
    MediaSource("cretalive.gr", "https://www.cretalive.gr/feed", "EL43", False, "Cretalive"),
    MediaSource("e-thessalia.gr", "https://e-thessalia.gr/feed/", "EL61", True, "e-thessalia"),
    MediaSource("lamiareport.gr", "https://www.lamiareport.gr/feed/", "EL64", False, "Lamia Report"),
    MediaSource("notospress.gr", "https://www.notospress.gr/feed/", "EL65", False, "Notos Press"),
    MediaSource("kozan.gr", "https://kozan.gr/feed/", "EL53", True, "Kozan.gr"),
)


@dataclass(frozen=True)
class FeedItem:
    url: str
    title: str
    summary: str
    content: str          # summary plus full content when the feed carries it (matching only)
    published_at: datetime | None


def _text_of(html_fragment: str | None) -> str:
    if not html_fragment:
        return ""
    return parse_html(html_fragment, "https://example.invalid/").text


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def parse_feed(payload: bytes) -> list[FeedItem]:
    """RSS 2.0 or Atom. Raises ValueError on content that is not a feed."""
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise ValueError(f"feed is not well-formed XML: {exc}") from exc
    items: list[FeedItem] = []
    if root.tag == f"{ATOM_NS}feed":
        for entry in root.findall(f"{ATOM_NS}entry"):
            link = next((el.get("href") for el in entry.findall(f"{ATOM_NS}link")
                         if el.get("rel", "alternate") == "alternate" and el.get("href")), None)
            title = _text_of(entry.findtext(f"{ATOM_NS}title"))
            summary = _text_of(entry.findtext(f"{ATOM_NS}summary"))
            content = _text_of(entry.findtext(f"{ATOM_NS}content"))
            if link and title:
                items.append(FeedItem(link.strip(), title, summary[:SUMMARY_LIMIT], f"{summary}\n{content}",
                                      _parse_date(entry.findtext(f"{ATOM_NS}published") or entry.findtext(f"{ATOM_NS}updated"))))
        return items
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise ValueError("not an RSS or Atom feed")
    for item in channel.findall("item"):
        link = (item.findtext("link") or "").strip()
        title = _text_of(item.findtext("title"))
        summary = _text_of(item.findtext("description"))
        content = _text_of(item.findtext(CONTENT_NS))
        if link and title and urlsplit(link).scheme in {"http", "https"}:
            items.append(FeedItem(link, title, summary[:SUMMARY_LIMIT], f"{summary}\n{content}",
                                  _parse_date(item.findtext("pubDate"))))
    return items


# --- matching ----------------------------------------------------------------

# Words that put a one-word name in a business context (folded stems).
BUSINESS_STEMS = ("ΕΤΑΙΡ", "ΑΝΑΔΟΧ", "ΣΥΜΒΑΣ", "ΔΙΑΓΩΝΙΣΜ", "ΚΑΤΑΣΚΕΥΑΣΤΙΚ", "ΟΜΙΛ", "ΠΡΟΣΦΟΡ", "ΕΡΓΟΛΑΒ",
                  "ΑΝΑΘΕΣ", "ΑΝΕΘΕΣ", "ΠΡΟΜΗΘΕΥΤ", "ΜΕΤΟΧ", "ΕΠΙΧΕΙΡΗΣ", "ΚΟΙΝΟΠΡΑΞ", "ΚΑΤΑΚΥΡΩΣ", "ΜΕΙΟΔΟΤ",
                  "ΧΡΗΜΑΤΙΣΤΗΡ", "ΚΥΚΛΟ ΕΡΓΑΣΙΩΝ", "ΚΥΚΛΟΣ ΕΡΓΑΣΙΩΝ")
_OPEN_QUOTES = set("«\"“„'‘΄`")
_CLOSE_QUOTES = set("»\"”'’΄`")


@dataclass(frozen=True)
class Mention:
    entity_id: object
    matched_name: str
    snippet: str
    confidence: float


class MentionMatcher:
    """Finds company aliases in text, token by token on folded text.

    Multi-word aliases match anywhere they are written as a name, with at
    least one capital letter ("TALOS digital system" is not DIGITAL SYSTEM
    Ε.Ε.). A one-word alias matches only when the text marks it as a name:
    written in capitals, in quotes, or followed by a legal form or "group"
    (ΑΕ, ΑΤΕ, ΟΜΙΛΟΣ…). A name followed by another country's company form
    ("Delta Medical Est") is another company."""

    def __init__(self, aliases: Iterable[Alias]) -> None:
        self._by_first: dict[str, list[Alias]] = {}
        for alias in aliases:
            self._by_first.setdefault(alias.tokens[0], []).append(alias)
        for entries in self._by_first.values():
            entries.sort(key=lambda a: -len(a.tokens))

    def __bool__(self) -> bool:
        return bool(self._by_first)

    @staticmethod
    def _single_word_confidence(text: str, folded_tokens: list[str], index: int, orig_start: int, orig_end: int) -> float:
        """0 when a one-word alias is probably an ordinary word here.

        A legal form or "group" right after it is enough. Capitals or quotes
        count only with business words nearby (company, contractor, contract,
        tender…), and capitals only when the neighbouring words are not in
        capitals too (tag lines, all-caps headlines)."""
        following = join_spelled_letters(" ".join(folded_tokens[index + 1:index + 6])).split()
        if following and following[0] in TEXT_LEGAL_MARKERS:
            return 0.8
        context = f" {fold(text[max(0, orig_start - 160):orig_end + 160])}"
        if not any(f" {stem}" in context for stem in BUSINESS_STEMS):
            return 0.0
        before = text[max(0, orig_start - 2):orig_start].strip()
        after = text[orig_end:orig_end + 2].strip()
        if before[-1:] in _OPEN_QUOTES and after[:1] in _CLOSE_QUOTES:
            return 0.7
        original = text[orig_start:orig_end]
        letters = [ch for ch in original if ch.isalpha()]
        if len(letters) >= 3 and all(ch.isupper() for ch in letters):
            neighbours = (text[max(0, orig_start - 30):orig_start].split()[-1:]
                          + text[orig_end:orig_end + 30].split()[:1])
            if any(any(ch.islower() for ch in word) for word in neighbours):
                return 0.7
        return 0.0

    def find(self, text: str) -> list[Mention]:
        if not text or not self._by_first:
            return []
        folded, offsets = folded_index(text)
        tokens: list[str] = []
        starts: list[int] = []
        position = 0
        for token in folded.split(" "):
            tokens.append(token)
            starts.append(position)
            position += len(token) + 1
        mentions: dict[object, Mention] = {}
        for index, token in enumerate(tokens):
            for alias in self._by_first.get(token, ()):
                size = len(alias.tokens)
                if tuple(tokens[index:index + size]) != alias.tokens:
                    continue
                end_token = index + size - 1
                orig_start = offsets[starts[index]]
                orig_end = offsets[starts[end_token] + len(tokens[end_token]) - 1] + 1
                if not any(ch.isupper() for ch in text[orig_start:orig_end]):
                    continue  # names are written with capitals; "digital system" is a phrase
                following = join_spelled_letters(" ".join(tokens[end_token + 1:end_token + 6])).split()
                if following and following[0] in FOREIGN_FORMS and following[0] not in alias.own_forms:
                    break  # another country's company of the same name; no shorter alias either
                if alias.person_like:
                    confidence = 0.85 if following and following[0] in TEXT_LEGAL_MARKERS else 0.0
                    if not confidence:
                        continue
                elif alias.single:
                    confidence = self._single_word_confidence(text, tokens, index, orig_start, orig_end)
                    if not confidence:
                        continue
                else:
                    confidence = 0.9 if alias.kind == "REGISTERED_NAME" else 0.85
                current = mentions.get(alias.entity_id)
                if current is None or confidence > current.confidence:
                    mentions[alias.entity_id] = Mention(
                        alias.entity_id, text[orig_start:orig_end],
                        snippet(text, orig_start, orig_end, width=SNIPPET_WIDTH), confidence,
                    )
                break
        return list(mentions.values())


# --- categories --------------------------------------------------------------

_CATEGORY_STEMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("DISPUTE", ("ΠΡΟΣΦΥΓ", "ΑΕΠΠ", "ΕΝΣΤΑΣ", "ΔΙΚΑΣΤ", "ΠΡΟΣΤΙΜ", "ΚΑΤΑΓΓΕΛ", "ΑΚΥΡΩΣ", "ΑΠΟΚΛΕΙΣΜ",
                 "ΕΙΣΑΓΓΕΛ", "ΑΝΑΣΤΟΛ", "ΔΙΑΦΘΟΡ")),
    ("AWARD", ("ΑΝΑΔΟΧ", "ΑΝΑΘΕΣ", "ΑΝΕΘΕΣ", "ΚΑΤΑΚΥΡΩΣ", "ΣΥΜΒΑΣ", "ΥΠΕΓΡΑΦ", "ΥΠΟΓΡΑΦ", "ΜΕΙΟΔΟΤ",
               "ΔΙΑΓΩΝΙΣΜ", "ΠΡΟΣΦΟΡ")),
    ("CORPORATE", ("ΕΞΑΓΟΡ", "ΣΥΓΧΩΝΕΥΣ", "ΜΕΤΟΧΙΚ", "ΜΕΤΟΧΩΝ", "ΚΥΚΛΟΣ ΕΡΓΑΣΙΩΝ", "ΚΥΚΛΟ ΕΡΓΑΣΙΩΝ",
                   "ΚΕΡΔΗ", "ΖΗΜΙΕΣ", "ΧΡΗΜΑΤΙΣΤΗΡ", "ΑΠΟΤΕΛΕΣΜΑΤΑ", "ΑΥΞΗΣΗ ΚΕΦΑΛΑΙΟΥ", "ΟΜΟΛΟΓ", "ΜΕΡΙΣΜ",
                   "ΚΟΙΝΟΠΡΑΞΙ")),
    ("PROJECT", ("ΕΡΓΟ", "ΕΡΓΑΣΙΕΣ", "ΚΑΤΑΣΚΕΥ", "ΕΓΚΑΙΝΙ", "ΠΑΡΑΔΟΣ", "ΑΠΟΚΑΤΑΣΤΑΣ", "ΑΝΑΒΑΘΜΙΣ",
                 "ΕΠΕΚΤΑΣ", "ΑΝΑΚΑΙΝΙΣ")),
)


def categorize(title: str, text: str) -> str:
    """Factual category from words in the headline first, then `text`
    (pass the snippet around the company, not the whole article)."""
    for haystack in (fold(title), fold(text)):
        padded = f" {haystack}"
        for category, stems in _CATEGORY_STEMS:
            if any(f" {stem}" in padded for stem in stems):
                return category
    return "OTHER"


def best_search_query(aliases: list[Alias]) -> str | None:
    """The alias a publisher search should use: the trade name if any, else
    the shortest registered core of at most four words. Names that read like
    a person's are not searched."""
    usable = [alias for alias in aliases if not alias.person_like]
    trade = [alias for alias in usable if alias.kind in {"TRADE_NAME", "FIRST_WORD"}]
    pool = trade or [alias for alias in usable if len(alias.tokens) <= 4]
    if not pool:
        return None
    return min(pool, key=lambda alias: len(alias.tokens)).text
