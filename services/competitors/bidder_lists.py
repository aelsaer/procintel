"""Link the bidders named in award decisions to companies and to the outcome.

The extractor (services/documents/bidders.py) says where a document names a
company as having made an offer. This module decides which of those places
describe *this* tender and who the companies are:

* a list counts only when an official winner of the process is in it. Award
  decisions also quote other tenders, and one board decision can approve many
  unrelated purchases;
* a sentence counts for a losing bidder only when it says the offer was
  rejected, and only next to a winner named in the same document;
* a name is linked by ΑΦΜ, or by an exact name (legal form, accents and
  Greek/Latin look-alikes ignored) that belongs to one ΑΦΜ, leaving out the
  records that mistyped ΑΦΜ create. Otherwise
  it stays a name, counted as a bidder but never shown as "X lost to Y".
"""

from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from services.documents.bidders import SENTENCE, BidderMention, has_legal_form, plain_text
from services.web_intel.names import COMMON_WORDS, LEGAL_TOKENS, join_spelled_letters
from services.web_intel.text import fold

WINNER, BIDDER = "WINNER", "BIDDER"
LIST_CONFIDENCE, REJECTED_CONFIDENCE, NAME_MATCH_FACTOR = 0.95, 0.9, 0.95

_LEGAL_KEYS = frozenset(fold(plain_text(token)) for token in LEGAL_TOKENS) | {
    "ΑΕΕ", "ΑΒΕΕ", "ΑΤΕΒΕ", "ΕΒΕΕ", "ΜΕΠΕ", "ΜΙΚΕ", "ΜΑΕ", "ΜΟΝ", "ΑΝΩΝΥΜΗ", "ΑΝΩΝΥΜΟΣ", "SΑ", "LΤD",
}
_JOINERS = {"ΚΑΙ", "ΤΟΥ", "ΤΗΣ", "ΣΙΑ", "Κ"}


@dataclass(frozen=True)
class Company:
    entity_id: uuid.UUID
    afm: str
    name: str
    acts: int = 0              # awards, contracts and payments under this ΑΦΜ
    registered: bool = False   # has a ΓΕΜΗ record


DOMINANCE = 10


def _owner(candidates: Iterable[Company]) -> Company | None:
    """The company a shared name means, if one clearly stands out: buyers
    mistype ΑΦΜ, and each slip leaves a record with the same name and one or
    two acts (BBD ΛΑΪΝΙΩΤΗΣ: 393 acts, and four records with one each)."""
    ranked = sorted(candidates, key=lambda c: (c.registered, c.acts), reverse=True)
    if len(ranked) == 1:
        return ranked[0]
    first, others = ranked[0], ranked[1:]
    if first.registered and all(not c.registered and first.acts >= DOMINANCE * max(c.acts, 1) for c in others):
        return first
    return None


def _tokens(name: str) -> list[str]:
    return join_spelled_letters(fold(plain_text(name).replace("&", " ΚΑΙ "))).split()


def name_keys(name: str) -> list[str]:
    """Comparison keys, most specific first: the whole name without its legal
    form, then only the part before the first legal form ("WATERA HELLAS ΑΒΕΕ
    ΣΥΣΤΗΜΑΤΩΝ…" is also "WATERA HELLAS")."""
    tokens = _tokens(name)
    whole = [t for t in tokens if t not in _LEGAL_KEYS and t not in _JOINERS]
    keys = [" ".join(whole)]
    for index, token in enumerate(tokens):
        if token in _LEGAL_KEYS and index:
            head = [t for t in tokens[:index] if t not in _LEGAL_KEYS and t not in _JOINERS]
            keys.append(" ".join(head))
            break
    return [key for key in dict.fromkeys(keys) if _usable(key)]


_FORM_FAMILIES = {
    "AE": ("ΑΕ", "ΑΤΕ", "ΑΒΕΕ", "ΑΕΒΕ", "ΑΒΕΤΕ", "ΑΤΕΒΕ", "ΑΤΕΕ", "ΑΕΕ", "ΑΞΤΕ", "ΕΒΕΕ", "ΜΑΕ", "ΑΝΩΝΥΜΗ",
           "ΑΝΩΝΥΜΟΣ", "SA", "AE", "SMSA"),
    "EPE": ("ΕΠΕ", "ΜΕΠΕ", "EPE", "ΠΕΡΙΟΡΙΣΜΕΝΗΣ"),
    "IKE": ("ΙΚΕ", "ΜΙΚΕ", "IKE", "PC", "SMPC", "ΙΔΙΩΤΙΚΗ", "ΚΕΦΑΛΑΙΟΥΧΙΚΗ"),
    "OE": ("ΟΕ", "ΟΜΟΡΡΥΘΜΗ"),
    "EE": ("ΕΕ", "ΕΤΕΡΟΡΡΥΘΜΗ"),
    "LTD": ("LTD", "LIMITED"),
    "GMBH": ("GMBH",), "INC": ("INC",), "SRL": ("SRL",), "SPA": ("SPA",),
}
_FAMILY_OF = {fold(plain_text(token)): family for family, tokens in _FORM_FAMILIES.items() for token in tokens}


def legal_form_families(name: str) -> frozenset[str]:
    """The company forms a name carries (AE for Α.Ε./ΑΝΩΝΥΜΗ/ΑΒΕΕ, IKE, EPE,
    OE, EE…). Empty for a person's name, which others can share; two names
    with different forms (ΑΝΕΛΙΞΗ Ο.Ε. and ΑΝΕΛΙΞΗ Ι.Κ.Ε.) are two companies."""
    return frozenset(_FAMILY_OF[token] for token in _tokens(name) if token in _FAMILY_OF)


def _usable(key: str) -> bool:
    tokens = key.split()
    if not tokens or sum(ch.isalpha() for ch in key) < 4:
        return False
    return not all(token in COMMON_WORDS or len(token) <= 2 for token in tokens)


class CompanyIndex:
    """Companies by ΑΦΜ and by unambiguous name.

    Each company comes with its registry names, which are trusted, and the
    other names our records saw for it. Those hold mistakes (a buyer typed
    ΔΕΗ next to another company's ΑΦΜ), so they count only when they
    resemble a trusted name."""

    def __init__(
        self, companies: Iterable[tuple[Company, Iterable[str | None], Iterable[str | None]]],
    ) -> None:
        self.by_afm: dict[str, Company] = {}
        owners: dict[str, dict[str, Company]] = {}
        for company, registry_names, seen_names in companies:
            kept = self.by_afm.setdefault(company.afm, company)
            trusted = [name for name in (company.name, *registry_names) if name]
            seen = [name for name in seen_names if name and any(similar_names(name, own) for own in trusted)]
            for name in (*trusted, *seen):
                for key in name_keys(name) if name else ():
                    owners.setdefault(key, {})[company.afm] = kept
        self.by_name = {key: owner for key, found in owners.items() if (owner := _owner(found.values()))}

    def find(self, name: str, afm: str | None) -> tuple[Company | None, str | None]:
        if afm:
            company = self.by_afm.get(afm)
            return company, "AFM" if company else None
        for key in name_keys(name):
            company = self.by_name.get(key)
            if company:
                return company, "NAME"
        return None, None


def similar_names(a: str, b: str) -> bool:
    """Loose test used only to recognise the winner under another spelling
    ("ΚΕΡΚ. ΚΑΤΑΣΚΕΥΑΣΤΙΚΗ" and "ΚΕΡΚΥΡΑΙΚΗ ΚΑΤΑΣΚΕΥΑΣΤΙΚΗ"), so a winner is
    never mistaken for a losing bidder."""
    left = [t for t in _tokens(a) if t not in _LEGAL_KEYS and t not in _JOINERS and len(t) > 1]
    right = [t for t in _tokens(b) if t not in _LEGAL_KEYS and t not in _JOINERS and len(t) > 1]
    if not left or not right:
        return False
    short, long = sorted((left, right), key=len)
    matched = sum(any(_same_word(x, y) for y in long) for x in short)
    return matched == len(short) if len(short) <= 2 else matched >= len(short) - 1


def _same_word(x: str, y: str) -> bool:
    if x == y:
        return True
    short, long = sorted((x, y), key=len)
    if len(short) >= 4:
        stem = max(4, len(short) - 2)
        if short[:stem] == long[:stem]:
            return True
    elif len(short) >= 2 and len(long) >= 6 and long.startswith(short):
        return True  # "ΑΝ." for "ΑΝΑΣΤΑΣΙΟΣ"
    sound = _consonants(x)
    return len(sound) >= 4 and sound == _consonants(y)


# Greek and Latin spellings of one name ("ΜΕΝΤΙΠΛΑΤ", "MEDIPLAT") share their
# consonants. Latin P was turned into Greek Ρ with the other look-alikes, so
# Π, Ρ and Latin R all count as one sound here.
_SOUNDS = (("ΝΤ", "D"), ("ΜΠ", "B"), ("ΓΚ", "G"), ("ΡΗ", "F"), ("ΤΗ", "8"), ("ΧΗ", "Χ"), ("CΗ", "Χ"), ("CΚ", "Κ"))
_SOUND_MAP = str.maketrans({
    "Δ": "D", "Γ": "G", "Φ": "F", "Θ": "8", "Λ": "L", "Σ": "S", "Π": "Ρ", "R": "Ρ", "C": "Κ", "Q": "Κ", "Β": "V",
    "B": "V", "W": "V", "Ξ": "Χ",
    **dict.fromkeys("ΑΕΗΙΟΥΩUJ", ""),
})


def _consonants(token: str) -> str:
    for pair, sound in _SOUNDS:
        token = token.replace(pair, sound)
    out: list[str] = []
    for ch in token.translate(_SOUND_MAP):
        if not out or out[-1] != ch:
            out.append(ch)
    return "".join(out)


@dataclass(frozen=True)
class TenderBidder:
    role: str                          # WINNER or BIDDER (made an offer, did not win)
    name: str
    company: Company | None
    matched_by: str | None             # AFM, NAME, or WINNER (the official winner, other spelling)
    confidence: float
    mention: BidderMention
    rejected: bool = False
    awarded_in_text: bool = False      # a bidder without an official award whom the decision seems to award


def tender_bidders(
    mentions: list[BidderMention], *, winners: Mapping[str, Company], index: CompanyIndex, buyer_name: str | None = None,
) -> list[TenderBidder]:
    """Bidders of one tender from one document. `winners` maps the ΑΦΜ of
    each official winner to its company; without one nothing is returned."""
    if not winners:
        return []
    winner_names = [(company, company.name) for company in winners.values()]

    def resolve(mention: BidderMention) -> TenderBidder:
        company, how = index.find(mention.name, mention.afm)
        if company and company.afm in winners:
            return TenderBidder(WINNER, mention.name, winners[company.afm], how, LIST_CONFIDENCE, mention,
                                mention.rejected)
        if mention.afm is None:
            for winner, name in winner_names:
                if similar_names(mention.name, name):
                    return TenderBidder(WINNER, mention.name, winner, "WINNER", LIST_CONFIDENCE, mention,
                                        mention.rejected)
        base = REJECTED_CONFIDENCE if mention.basis == SENTENCE else LIST_CONFIDENCE
        return TenderBidder(BIDDER, mention.name, company, how, round(base * (NAME_MATCH_FACTOR if how == "NAME" else 1), 4),
                            mention, mention.rejected, mention.awarded)

    resolved = [resolve(mention) for mention in mentions]
    groups: dict[int, list[TenderBidder]] = {}
    for item in resolved:
        groups.setdefault(item.mention.group, []).append(item)
    accepted = [
        item for group, items in groups.items()
        if group and any(i.role == WINNER for i in items) for item in items
    ]
    winner_named = any(item.role == WINNER for item in resolved)
    if winner_named:
        accepted += [item for item in groups.get(0, []) if item.role == WINNER or item.rejected]

    merged: dict[str, TenderBidder] = {}
    for item in accepted:
        if item.company is None and not has_legal_form(item.name):
            continue  # an unknown name without a legal form may be anything
        if buyer_name and item.role == BIDDER and similar_names(item.name, buyer_name):
            continue
        key = item.company.afm if item.company else "name:" + (name_keys(item.name) or [item.name])[0]
        kept = merged.get(key)
        if kept is None:
            merged[key] = item
            continue
        merged[key] = TenderBidder(
            kept.role, kept.name, kept.company, kept.matched_by, max(kept.confidence, item.confidence), kept.mention,
            kept.rejected or item.rejected, kept.awarded_in_text or item.awarded_in_text,
        )
    return _drop_spelling_variants(list(merged.values()))


_OFFER_NUMBER = re.compile(r"^\W{0,30}(?:\D{0,24})(\d{4,7}(?:/\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4})?)(?!\d)")


def list_key(mentions: list[BidderMention]) -> str | None:
    """Identity of the tender behind a bidder list: who is in it, with their
    offer or protocol numbers where the list gives them.

    ΚΗΜΔΗΣ records the lots of one tender as separate awards, each with its
    own winner and the same decision attached (stamped, so the files differ).
    Awards whose lists share this key are one tender, and everyone who won
    any of them is a winner of it."""
    groups: dict[int, dict[str, str]] = {}
    for mention in mentions:
        if mention.group == 0:
            continue
        name = (name_keys(mention.name) or [fold(plain_text(mention.name))])[0]
        rest = mention.quote[mention.quote.find(mention.name) + len(mention.name):] if mention.name in mention.quote else ""
        number = _OFFER_NUMBER.match(rest)
        groups.setdefault(mention.group, {}).setdefault(name, number.group(1) if number else "")
    lists = [names for names in groups.values() if len(names) >= 2]
    if not lists:
        return None
    best = min(lists, key=lambda names: (-len(names), -sum(map(bool, names.values())), sorted(names.items())))
    return hashlib.sha256(repr(sorted(best.items())).encode()).hexdigest()[:32]


def _drop_spelling_variants(bidders: list[TenderBidder]) -> list[TenderBidder]:
    """An unlinked name that is another spelling of a listed bidder is not one more bidder."""
    linked = [item for item in bidders if item.company]
    kept = list(linked)
    for item in bidders:
        if item.company is None and not any(similar_names(item.name, other.name) for other in kept):
            kept.append(item)
    return kept
