"""Facts a company states about itself on its website.

Each fact keeps the page and a short quote it came from. Only company-level
facts are kept: certifications, office postcodes, public bodies it names as
clients, service headings and company social profiles. E-mail addresses,
phone numbers and people's names are never extracted.
"""

from __future__ import annotations

import bisect
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from .html_extract import Page
from .names import core_name
from .text import fold

CERTIFICATION = "CERTIFICATION"
OFFICE = "OFFICE"
REFERENCE = "REFERENCE"
SERVICE = "SERVICE"
SOCIAL_PROFILE = "SOCIAL_PROFILE"

QUOTE_WIDTH = 200


@dataclass(frozen=True)
class WebFact:
    fact_type: str
    value: str
    normalized_value: str
    evidence_url: str
    evidence_quote: str | None = None
    postal_code: str | None = None
    nuts_code: str | None = None
    related_entity_id: object | None = None


def _quote(text: str, start: int, end: int) -> str:
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    line_end = len(text) if line_end == -1 else line_end
    line = text[line_start:line_end].strip()
    if len(line) <= QUOTE_WIDTH:
        return line
    offset = start - line_start
    left = max(0, offset - QUOTE_WIDTH // 2)
    return ("…" if left else "") + line[left:left + QUOTE_WIDTH].strip() + "…"


# --- certifications ----------------------------------------------------------

_ISO = re.compile(
    r"\bISO\s*[:\-]?\s*(9001|14001|45001|27001|27701|22000|13485|50001|39001|37001|20000(?:-1)?|22301|10002|28000|41001|55001|15189|17025|3834)\b",
    re.IGNORECASE,
)
_OTHER_CERTS = (
    (re.compile(r"\bOHSAS\s*18001\b", re.IGNORECASE), "OHSAS 18001"),
    (re.compile(r"\bHACCP\b"), "HACCP"),
    (re.compile(r"\bEMAS\b"), "EMAS"),
    (re.compile(r"\bGMP\b"), "GMP"),
    (re.compile(r"\bCE\s+mark", re.IGNORECASE), "CE"),
)
_REGISTRY = re.compile(r"\b(Μ\.?\s?Ε\.?\s?Ε\.?\s?Π\.?|Μ\.?\s?Η\.?\s?Τ\.?\s?Ε\.?|ΜΗ\.?Μ\.?Ε\.?Δ\.?)(?=[\s,.;:)»]|$)")
_CLASS = re.compile(r"(\d)\s*(?:η|ης|ΗΣ|Η)\s*(?:τάξη|τάξης|ΤΑΞΗ|ΤΑΞΗΣ)|(?:τάξη|τάξης|ΤΑΞΗ|ΤΑΞΗΣ)\s*(\d)")


def certifications(page: Page) -> list[WebFact]:
    facts: dict[str, WebFact] = {}
    text = page.text
    for match in _ISO.finditer(text):
        value = f"ISO {match.group(1).upper()}"
        facts.setdefault(value, WebFact(CERTIFICATION, value, value, page.url, _quote(text, match.start(), match.end())))
    for pattern, value in _OTHER_CERTS:
        match = pattern.search(text)
        if match:
            facts.setdefault(value, WebFact(CERTIFICATION, value, value, page.url, _quote(text, match.start(), match.end())))
    for match in _REGISTRY.finditer(text):
        registry = fold(match.group(1)).replace(" ", "")
        registry = {"ΜΕΕΠ": "ΜΕΕΠ", "ΜΗΤΕ": "ΜΗΤΕ", "ΜΗΜΕΔ": "ΜΗΜΕΔ"}.get(registry, registry)
        window = text[match.end():match.end() + 80]
        grade = _CLASS.search(window)
        value = f"{registry} τάξη {grade.group(1) or grade.group(2)}" if grade else registry
        facts.setdefault(fold(value), WebFact(CERTIFICATION, value, fold(value), page.url, _quote(text, match.start(), match.end())))
    return list(facts.values())


# --- offices -----------------------------------------------------------------

_TK = re.compile(r"(?:Τ\.?[ \t]?Κ\.?|T\.?[ \t]?K\.?|ΤΚ|Ταχ\.?[ \t]?Κωδ\.?)[ \t]*:?[ \t]*(\d{3})[ \t]?(\d{2})(?!\d)")
# "144 51 Μεταμόρφωση" (postcode then town) and "Athens – 11525" (town then postcode), on one line.
_POSTCODE_TOWN = re.compile(
    r"(?<![\d.,])(\d{3})[ \t]?(\d{2})(?![\d.,])[ \t]*[,\-–]?[ \t]*[Α-ΩΆΈΉΊΌΎΏ][Α-Ωα-ωάέήίόύώϊϋΐΰΆΈΉΊΌΎΏ]{2,}"
)
_TOWN_POSTCODE = re.compile(r"[A-Za-zΑ-Ωα-ωάέήίόύώ]{3,}[ \t]*[,\-–][ \t]*(\d{3})[ \t]?(\d{2})(?![\d.,])")


def offices(page: Page, postcode_nuts: Mapping[str, str]) -> list[WebFact]:
    """Postcodes printed as an address (after Τ.Κ. or before a town name)
    that exist in the Greek postcode table."""
    found: dict[str, WebFact] = {}
    text = page.text
    for pattern in (_TK, _POSTCODE_TOWN, _TOWN_POSTCODE):
        for match in pattern.finditer(text):
            code = match.group(1) + match.group(2)
            nuts = postcode_nuts.get(code)
            if not nuts or code in found:
                continue
            found[code] = WebFact(
                OFFICE, f"{code[:3]} {code[3:]}", code, page.url,
                _quote(text, match.start(), match.end()), postal_code=code, nuts_code=nuts,
            )
    return list(found.values())


# --- references to public bodies -------------------------------------------------

_BODY_HEADS = (
    (("ΔΗΜΟΣ", "ΔΗΜΟΥ", "ΔΗΜΟ"), "ΔΗΜΟΣ"),
    (("ΠΕΡΙΦΕΡΕΙΑΚΗ ΕΝΟΤΗΤΑ", "ΠΕΡΙΦΕΡΕΙΑΚΗΣ ΕΝΟΤΗΤΑΣ"), "ΠΕΡΙΦΕΡΕΙΑΚΗ ΕΝΟΤΗΤΑ"),
    (("ΠΕΡΙΦΕΡΕΙΑ", "ΠΕΡΙΦΕΡΕΙΑΣ"), "ΠΕΡΙΦΕΡΕΙΑ"),
    (("ΓΕΝΙΚΟ ΝΟΣΟΚΟΜΕΙΟ", "ΓΕΝΙΚΟΥ ΝΟΣΟΚΟΜΕΙΟΥ"), "ΓΕΝΙΚΟ ΝΟΣΟΚΟΜΕΙΟ"),
    (("ΠΑΝΕΠΙΣΤΗΜΙΑΚΟ ΓΕΝΙΚΟ ΝΟΣΟΚΟΜΕΙΟ", "ΠΑΝΕΠΙΣΤΗΜΙΑΚΟΥ ΓΕΝΙΚΟΥ ΝΟΣΟΚΟΜΕΙΟΥ"), "ΠΑΝΕΠΙΣΤΗΜΙΑΚΟ ΓΕΝΙΚΟ ΝΟΣΟΚΟΜΕΙΟ"),
    (("ΠΑΝΕΠΙΣΤΗΜΙΟ", "ΠΑΝΕΠΙΣΤΗΜΙΟΥ"), "ΠΑΝΕΠΙΣΤΗΜΙΟ"),
    (("ΔΕΥΑ",), "ΔΕΥΑ"),
    (("ΥΠΟΥΡΓΕΙΟ", "ΥΠΟΥΡΓΕΙΟΥ"), "ΥΠΟΥΡΓΕΙΟ"),
    (("ΟΡΓΑΝΙΣΜΟΣ ΛΙΜΕΝΟΣ", "ΟΡΓΑΝΙΣΜΟΥ ΛΙΜΕΝΟΣ"), "ΟΡΓΑΝΙΣΜΟΣ ΛΙΜΕΝΟΣ"),
)
_HEAD_LOOKUP = sorted(
    ((tuple(form.split()), canonical) for forms, canonical in _BODY_HEADS for form in forms),
    key=lambda item: -len(item[0]),
)


class BuyerIndex:
    """Folded public-body names -> entity id, with unique-prefix lookup."""

    def __init__(self, buyers: Iterable[tuple[object, str]]) -> None:
        names: dict[str, set[object]] = {}
        for entity_id, name in buyers:
            folded = fold(name or "")
            if folded:
                names.setdefault(folded, set()).add(entity_id)
        self._exact = {name: next(iter(ids)) for name, ids in names.items() if len(ids) == 1}
        self._sorted = sorted(names)

    def resolve(self, candidate: str) -> tuple[object, str] | None:
        if candidate in self._exact:
            return self._exact[candidate], candidate
        prefix = candidate + " "
        start = bisect.bisect_left(self._sorted, prefix)
        matches = []
        for name in self._sorted[start:]:
            if not name.startswith(prefix):
                break
            matches.append(name)
            if len(matches) > 1:
                return None
        if len(matches) == 1 and matches[0] in self._exact:
            return self._exact[matches[0]], matches[0]
        return None


def references(page: Page, buyers: BuyerIndex, *, max_words: int = 4) -> list[WebFact]:
    """Public bodies the page names that match a buyer in our data."""
    tokens = fold(page.text).split()
    found: dict[str, WebFact] = {}
    i = 0
    while i < len(tokens):
        head = next(
            ((form, canonical) for form, canonical in _HEAD_LOOKUP if tuple(tokens[i:i + len(form)]) == form),
            None,
        )
        if head is None:
            i += 1
            continue
        form, canonical = head
        rest = tokens[i + len(form): i + len(form) + max_words]
        for size in range(len(rest), 0, -1):
            resolved = buyers.resolve(f"{canonical} {' '.join(rest[:size])}")
            if resolved:
                entity_id, name = resolved
                if name not in found:
                    quote_text = " ".join(tokens[max(0, i - 8): i + len(form) + size + 8])
                    found[name] = WebFact(
                        REFERENCE, name, name, page.url, quote_text[:QUOTE_WIDTH], related_entity_id=entity_id,
                    )
                break
        i += len(form)
    return list(found.values())


# --- services ---------------------------------------------------------------

_GENERIC_HEADINGS = frozenset(fold(value) for value in (
    "Υπηρεσίες", "Οι υπηρεσίες μας", "Προϊόντα", "Τα προϊόντα μας", "Επικοινωνία", "Η εταιρεία", "Εταιρεία",
    "Σχετικά με εμάς", "Ποιοι είμαστε", "Νέα", "Ειδήσεις", "Blog", "Έργα", "Πελάτες", "Services", "Products",
    "Contact", "About", "About us", "News", "Home", "Αρχική", "Menu", "Μενού", "Πιστοποιήσεις", "Certifications",
    "Our services", "Projects", "Clients", "Read more", "Περισσότερα", "Διαβάστε περισσότερα",
))


_SENTENCE = re.compile(r"[.!?;…]\s|[.!?;…]$")


def services(page: Page, *, limit: int = 15) -> list[WebFact]:
    """Headings of a services or products page that name an offering
    (short, one line, not a sentence or slogan)."""
    facts: dict[str, WebFact] = {}
    for heading in page.headings:
        words = heading.split()
        folded = fold(heading)
        if not (2 <= len(words) <= 8) or len(heading) > 70 or folded in _GENERIC_HEADINGS:
            continue
        if "\n" in heading or _SENTENCE.search(heading) or sum(ch.isdigit() for ch in heading) > 4 or "@" in heading:
            continue
        facts.setdefault(folded, WebFact(SERVICE, heading, folded, page.url, heading))
        if len(facts) >= limit:
            break
    return list(facts.values())


# --- social profiles -----------------------------------------------------------

_SOCIAL = {
    "facebook.com": re.compile(r"^/(?!sharer|share|dialog|plugins|login|groups/|events/|profile\.php)[\w.\-]{3,}/?$"),
    "linkedin.com": re.compile(r"^/company/[\w.\-%]+/?$"),
    "instagram.com": re.compile(r"^/(?!p/|explore|accounts)[\w.]{3,}/?$"),
    "youtube.com": re.compile(r"^/(?:channel/[\w\-]+|c/[\w\-]+|user/[\w\-]+|@[\w.\-]+)/?$"),
    "x.com": re.compile(r"^/(?!intent|share|home)\w{2,}/?$"),
    "twitter.com": re.compile(r"^/(?!intent|share|home)\w{2,}/?$"),
}


def social_profiles(page: Page) -> list[WebFact]:
    facts: dict[str, WebFact] = {}
    for href, _text in page.links:
        parts = urlsplit(href)
        host = (parts.hostname or "").lower()
        host = host[4:] if host.startswith("www.") else host
        host = host[2:] if host.startswith(("m.", "el.")) and host[2:] in _SOCIAL else host
        pattern = _SOCIAL.get(host)
        if pattern and pattern.match(parts.path):
            normalized = f"{host}{parts.path.rstrip('/').lower()}"
            facts.setdefault(normalized, WebFact(SOCIAL_PROFILE, f"https://{host}{parts.path}", normalized, page.url))
    return list(facts.values())


# --- verification --------------------------------------------------------------

AFM_ON_SITE = "AFM_ON_SITE"
REGISTRY_DECLARED = "REGISTRY_DECLARED"
NAME_ON_SITE = "NAME_ON_SITE"
UNVERIFIED = "UNVERIFIED"
VERIFICATION_RANK = {AFM_ON_SITE: 3, REGISTRY_DECLARED: 2, NAME_ON_SITE: 1, UNVERIFIED: 0}


def verify_site(
    pages: Iterable[Page],
    *,
    afm: str | None,
    names: Iterable[str | None],
    registry_declared: bool,
) -> str:
    """How sure we are the site belongs to the company."""
    texts = [page.title + "\n" + page.text for page in pages]
    if afm and len(afm) == 9:
        pattern = re.compile(rf"(?<!\d){afm[:3]}[\s.]?{afm[3:6]}[\s.]?{afm[6:]}(?!\d)")
        if any(pattern.search(text) for text in texts):
            return AFM_ON_SITE
    if registry_declared:
        return REGISTRY_DECLARED
    cores = [core for core in (core_name(name) for name in names) if len(core.replace(" ", "")) >= 5]
    if cores:
        folded_pages = [f" {fold(text)} " for text in texts]
        if any(f" {core} " in page for core in cores for page in folded_pages):
            return NAME_ON_SITE
    return UNVERIFIED
