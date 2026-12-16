"""Bidders named in award decisions and evaluation minutes (AI-01, rules only).

Award decisions say who made an offer in a few recurring shapes:

* a numbered list or table after "υπέβαλαν προσφορά οι εξής", "ΠΙΝΑΚΑΣ
  ΔΙΑΓΩΝΙΖΟΜΕΝΩΝ" or a header such as "Οικονομικός Φορέας / Α/Α Υποβολής";
* a stated number of offers followed by exactly that many names ("τρεις (3)
  προσφορές: …"), numbered or in bullets. The count vouches for the list;
* table rows without numbering that end in the ΕΣΗΔΗΣ offer number;
* sentences: "απορρίφθηκε η προσφορά του οικονομικού φορέα «Χ»".

A wrong "X lost to Y" is worse than a missing one, so a name alone never
counts: it has to sit in one of those places, numbering must run in sequence,
and committee members, invited companies and document titles are left out.
Linking a name to a company happens later (services/competitors/bidder_lists.py).

All patterns run on `plain`, an upper-case copy of the text without accents
that keeps every character position, so quotes come from the original.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from .entities import valid_greek_afm

EXTRACTOR_VERSION = "bidders-2"
LIST, TABLE, SENTENCE = "LIST", "TABLE", "SENTENCE"
MAX_ITEMS = 40
QUOTE_WIDTH = 240

# Latin capitals that look like Greek ones; Greek documents mix them freely.
_HOMOGLYPHS = str.maketrans("ABEHIKMNOPTXYZ", "ΑΒΕΗΙΚΜΝΟΡΤΧΥΖ")


@dataclass(frozen=True)
class BidderMention:
    name: str
    afm: str | None
    page: int
    basis: str                       # LIST, TABLE or SENTENCE
    quote: str
    group: int = 0                   # rows of one list share a group; 0 for sentences
    rejected: bool = False
    awarded: bool = False            # the decision awards something to this bidder (or may do so)


def plain_text(text: str) -> str:
    """Upper case without accents, Latin look-alikes as Greek, same length."""
    out: list[str] = []
    for ch in text:
        base = unicodedata.normalize("NFD", ch)[0]
        upper = base.upper()
        out.append(upper if len(upper) == 1 else base)
    return "".join(out).translate(_HOMOGLYPHS)


# --- vocabulary (in `plain` form: Latin look-alikes are Greek letters) ---------

_LEGAL = (
    r"(?:Α\s?\.?\s?Β\s?\.?\s?Ε\s?\.?\s?Τ?\s?\.?\s?Ε|Α\s?\.?\s?Ε\s?\.?\s?Β\s?\.?\s?Ε|Α\s?\.?\s?Τ\s?\.?\s?Ε\s?\.?\s?(?:Β\s?\.?\s?Ε)?"
    r"|Ι\s?\.?\s?Κ\s?\.?\s?Ε|Ε\s?\.?\s?Π\s?\.?\s?Ε|Ε\s?\.?\s?Β\s?\.?\s?Ε\s?\.?\s?Ε|Α\s?\.?\s?Ε|Ο\s?\.?\s?Ε|Ε\s?\.?\s?Ε|S\s?\.?\s?Α|LΤD"
    r"|ΑΝΩΝΥΜ\w+\s+(?:\w+\s+){0,4}ΕΤΑΙΡ\w+|ΕΤΑΙΡ\w+\s+ΠΕΡΙΟΡΙΣΜΕΝΗΣ\s+ΕΥΘΥΝΗΣ|ΙΔΙΩΤΙΚΗ\s+ΚΕΦΑΛΑΙΟΥΧΙΚΗ\s+ΕΤΑΙΡ\w+)"
)
_LEGAL_END = re.compile(rf"(?<![Α-ΩA-Z]){_LEGAL}\.?(?![Α-ΩA-Z])")
_AFM = re.compile(r"Α\s?\.?\s?Φ\s?\.?\s?Μ\s?\.?\s*[:.]?\s*(?:EL\s*)?(\d{9})(?!\d)")

_SUBMITTED = (
    r"(?:ΥΠΕΒΑΛ(?:Λ?ΑΝ|ΛΕ|Ε)|ΥΠΟΒΛΗΘΗΚ(?:ΑΝ|Ε)|ΥΠΕΒΛΗΘΗΣΑΝ|ΚΑΤΑΤΕΘΗΚ(?:ΑΝ|Ε)|ΚΑΤΕΘΕΣ(?:ΑΝ|Ε)|ΑΝΤΑΠΟΚΡΙΘΗΚ(?:ΑΝ|Ε)"
    r"|ΕΛΗΦΘΗΣΑΝ|ΠΑΡΕΛΗΦΘΗΣΑΝ|ΑΠΕΣΤΕΙΛΑΝ|ΠΡΟΣΚΟΜΙΣΑΝ|ΥΠΑΡΧΟΥΝ)"
)
_LIST_ANCHOR = re.compile(
    rf"{_SUBMITTED}[^.;]{{0,160}}?ΠΡΟΣΦΟΡ|ΠΡΟΣΦΟΡ\w*[^.;]{{0,120}}?{_SUBMITTED}"
    r"|(?:ΣΥΜΜΕΤΕΙΧ(?:ΑΝ|Ε)|ΣΥΜΜΕΤΕΧΟΥΝ|ΕΛΑΒΑΝ\s+ΜΕΡΟΣ)[^.;]{0,80}?(?:ΕΤΑΙΡΕΙ|ΟΙΚΟΝΟΜΙΚΟΙ\s+ΦΟΡΕΙΣ|ΕΠΙΧΕΙΡΗΣ|ΔΙΑΓΩΝΙΖΟΜΕΝ|ΕΡΓΟΛΗΠΤ)"
    r"|ΠΙΝΑΚΑΣ\s+(?:ΔΙΑΓΩΝΙΖΟΜΕΝ|ΣΥΜΜΕΤΕΧΟΝΤ|ΣΥΜΜΕΤΟΧ|ΠΡΟΣΦΕΡΟΝΤ|ΚΑΤΑΤΑΞΗΣ|ΜΕΙΟΔΟΣΙΑΣ|ΜΕΙΟΔΟΤΩΝ)"
    r"|(?:ΥΠΟΨΗΦΙΟΙ|ΠΡΟΣΦΕΡΟΝΤΕΣ|ΣΥΜΜΕΤΕΧΟΝΤΕΣ)\s+(?:ΟΙΚΟΝΟΜΙΚΟΙ\s+ΦΟΡΕΙΣ|ΑΝΑΔΟΧΟΙ)\s*(?:ΕΙΝΑΙ|:)"
)
_TABLE_ANCHOR = re.compile(
    r"(?:ΥΠΟΨΗΦΙ\w*|ΠΡΟΣΦΕΡ\w*|ΣΥΜΜΕΤΕΧ\w*|ΔΙΑΓΩΝΙΖΟΜΕΝ\w*|ΟΙΚΟΝΟΜΙΚ\w*\s+ΦΟΡΕ\w*|ΕΠΩΝΥΜΙΑ\w*)[^.;:]{0,70}?"
    r"(?:Α\s?/\s?Α|ΑΡΙΘ\w*|ΑΡ|ΚΩΔΙΚΟΣ|ΗΜΕΡΟΜΗΝΙΑ|ΗΜ/ΝΙΑ)\W{0,3}\s*(?:ΚΑΙ\s+ΩΡΑ\s+)?(?:ΗΛΕΚΤΡΟΝΙΚ\w*\s+|ΕΝΤΥΠ\w*\s+|ΠΡΩΤ\w*\W+)?"
    r"(?:ΣΥΣΤΗΜΑΤΟΣ|ΠΡΟΣΦΟΡ\w*|ΥΠΟΒΟΛΗΣ|ΦΑΚΕΛΟΥ|ΕΣΗΔΗΣ)"
)
_NUMBER_WORDS = {
    "ΔΥΟ": 2, "ΤΡΕΙΣ": 3, "ΤΡΙΩΝ": 3, "ΤΕΣΣΕΡΙΣ": 4, "ΤΕΣΣΕΡΕΙΣ": 4, "ΠΕΝΤΕ": 5, "ΕΞΙ": 6, "ΕΠΤΑ": 7, "ΕΦΤΑ": 7,
    "ΟΚΤΩ": 8, "ΟΧΤΩ": 8, "ΕΝΝΕΑ": 9, "ΕΝΝΙΑ": 9, "ΔΕΚΑ": 10,
}
_COUNT_ANCHOR = re.compile(
    rf"(?:(?<![Α-ΩA-Z])(?P<word>{'|'.join(_NUMBER_WORDS)})\s*(?:\(\s*0?\d{{1,2}}\s*\))?|\(?\s*(?<![\d./])0?(?P<digit>[2-9]|1\d)\s*\)?)"
    r"\s+(?:(?:ΥΠΟΒΛΗΘ|ΕΜΠΡΟΘΕΣΜ|ΗΛΕΚΤΡΟΝΙΚ|ΟΙΚΟΝΟΜΙΚ|ΕΓΓΡΑΦ|ΣΦΡΑΓΙΣΜΕΝ|ΕΓΚΥΡ|ΥΠΟΨΗΦΙ|ΣΥΜΜΕΤΕΧ)\w+\s+){0,2}"
    r"(?:ΠΡΟΣΦΟΡΕΣ|ΟΙΚΟΝΟΜΙΚΟΙ\s+ΦΟΡΕΙΣ|ΥΠΟΨΗΦΙΟΙ|ΕΤΑΙΡΕΙΕΣ|ΣΥΜΜΕΤΕΧΟΝΤΕΣ|ΠΡΟΣΦΕΡΟΝΤΕΣ|ΔΙΑΓΩΝΙΖΟΜΕΝΟΙ)"
)
# Wording that makes a nearby list something other than the bidders.
_NOT_BIDDERS = re.compile(
    r"ΠΡΟΣΚΛΗΘΗΚΑΝ|ΠΡΟΣΚΛΗΣΗ\s+(?:ΑΠΕΣΤΑΛΗ|ΕΣΤΑΛΗ)|ΚΑΜΙΑ\s+ΠΡΟΣΦΟΡΑ|ΜΕΛΗ\s+ΤΗΣ\s+ΕΠΙΤΡΟΠΗΣ|ΣΥΝΕΔΡΙΑΣΗ\s+ΣΥΜΜΕΤΕΙΧ"
    r"|ΔΙΚΑΙΟΛΟΓΗΤΙΚΑ\s*(?:ΕΙΝΑΙ|:)|ΕΓΓΡΑΦΑ\s*(?:ΕΙΝΑΙ|:)"
)
_ONLY_ONE = re.compile(r"ΜΟΝΟ\s+(?:ΑΠΟ\s+)?(?:ΤΟΝ|ΤΗΝ|Ο|Η|ΕΝΑΣ|ΜΙΑ)\s|ΔΕΝ\s+ΥΠΕΒΑΛ|ΔΕΝ\s+ΚΑΤΕΘΕΣ|ΔΕΝ\s+ΑΝΤΑΠΟΚΡ")
_NAME_END = re.compile(
    r"\s*(?:[,;|(\[–-]\s*)?(?:(?:ΜΕ\s+)?Α\s?\.?\s?Φ\s?\.?\s?Μ\b|VΑΤ\b|Δ\s?\.?\s?Ο\s?\.?\s?Υ\b|ΕΔΡΑ\b|ΤΗΛ\b|ΤΗΛΕΦ|FΑΧ\b|Τ\s?\.\s?Κ\b|ΕΜΑΙL|Ε-ΜΑΙL"
    r"|ΟΔΟΣ\b|ΔΙΕΥΘΥΝΣΗ\b|ΜΕ\s+ΑΡ|ΜΕ\s+ΑΡΙΘ|ΜΕ\s+Α/Α|ΜΕ\s+ΕΔΡΑ|ΑΡ\.?\s*ΠΡΩΤ|ΥΠ\W{0,2}\s*ΑΡ|ΠΡΟΣΦΟΡ|ΠΟΣΟ\b|ΣΥΝΟΛΙΚ|ΗΜΕΡΟΜΗΝ|ΥΠΕΒΑΛ|ΚΑΤΕΘΕΣ"
    r"|ΓΙΑ\s+Τ|ΜΕ\s+ΠΡΟΣΦΕΡΟΜ|ΜΕ\s+ΝΟΜΙΜΟ|ΜΕ\s+ΔΙΑΚΡΙΤΙΚ|ΜΕ\s+ΠΟΣΟΣΤΟ|ΜΕ\s+ΕΚΠΤΩΣΗ|ΝΑΙ\b|ΟΧΙ\b|ΑΠΟΔΕΚΤ|ΕΓΚΥΡ|ΠΛΗΡΗΣ|ΕΚΠΡΟΣΩΠ|ΗΤΟΙ\b|ΣΤΙΣ\b|ΣΤΟ\s|ΤΜΗΜΑ\b|€)"
    r"|\s*[|;:]|\s+[-–]+\s*\d|\s*\(?\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|\s*\d{4,}|\s+\d{1,3}(?:\.\d{3})*,\d{2}|\n\s*\n"
)
_NAME_PREFIX = re.compile(
    r"^(?:(?:Η|Ο|ΟΙ|ΤΗΣ|ΤΟΥ|ΤΗΝ|ΤΟΝ|ΑΠΟ)\s+|(?:ΣΥΜΜΕΤΕΧ\w+|ΥΠΟΨΗΦΙ\w+|ΠΡΟΣΦΕΡ\w+)\s+|ΟΙΚΟΝΟΜΙΚ\w+\s+ΦΟΡΕ\w+\W*|ΕΤΑΙΡΕΙ\w+\W+|ΕΤΑΙΡΙ\w+\W+"
    r"|ΠΡΟΜΗΘΕΥΤ\w+\W+|ΕΠΙΧΕΙΡΗΣ\w+\W+|ΕΝΩΣΗ\s+(?:ΟΙΚΟΝΟΜΙΚΩΝ\s+ΦΟΡΕΩΝ|ΕΤΑΙΡΕΙΩΝ)\W*|ΜΕ\s+(?:ΤΗΝ\s+)?ΕΠΩΝΥΜΙΑ\W*|ΕΠΩΝΥΜΙΑ\W+)+"
)
_NOT_A_NAME = re.compile(
    r"\b(?:ΜΕΛΟΣ|ΜΕΛΗ|ΠΡΟΕΔΡ\w+|ΑΝΤΙΠΡΟΕΔΡ\w+|ΓΡΑΜΜΑΤΕ\w+|ΔΗΜΑΡΧ\w+|ΔΙΕΥΘΥΝΤ\w+|ΑΠΟΦΑΣ\w+|ΦΕΚ|ΔΙΑΚΗΡΥΞ\w*|ΔΙΑΓΩΝΙΣΜ\w+|ΠΡΟΣΚΛΗΣ\w+|ΕΓΓΡΑΦ\w+"
    r"|ΔΙΚΑΙΟΛΟΓΗΤΙΚ\w+|ΠΙΣΤΟΠΟΙΗΤΙΚ\w+|ΕΓΓΥΗΤΙΚ\w+|ΔΗΛΩΣ\w+|ΕΕΕΣ|ΤΕΥΔ|ΠΡΑΚΤΙΚ\w+|ΣΥΜΒΑΣ\w+|ΠΡΟΫΠΟΛΟΓ\w+|ΠΡΟΥΠΟΛΟΓ\w+|ΠΑΡΑΡΤΗΜΑ|ΑΡΘΡ\w+"
    r"|ΠΡΟΣΦΟΡ\w*|ΕΝΗΜΕΡΟΤΗΤΑ|ΑΝΑΘΕΣ\w+|ΕΓΚΡΙΝ\w+|ΑΠΟΔΟΧ\w+|ΕΣΗΔΗΣ|ΤΟ\s+ΑΠΟ|ΤΙΣ"
    r"|ΝΟΜΟΥ?|ΚΡΙΤΗΡΙ\w+|ΠΡΟΔΙΑΓΡΑΦ\w+|ΕΠΙΤΡΟΠ\w+|ΥΠΟΥΡΓΕΙ\w+|ΔΗΜΟΣ|ΔΗΜΟΥ|ΝΟΣΟΚΟΜΕΙΟ|ΠΑΝΕΠΙΣΤΗΜΙΟ|ΠΕΡΙΦΕΡΕΙΑ|ΚΑΤΑΣΤΑΣ\w+|ΑΝΑΛΥΣ\w+"
    r"|ΤΗΝ|ΤΟΝ|ΟΤΙ|ΟΠΟΙ\w+|ΠΡΕΠΕΙ|ΔΕΝ|ΕΙΝΑΙ|ΕΧΕΙ|ΝΑ|ΘΑ|ΣΥΜΦΩΝΑ|ΚΑΤΑ|ΣΕΛΙΔΑ|ΑΔΑ|ΑΔΑΜ|CΡV)\b"
)
_REJECTED = re.compile(r"ΑΠΟΡΡΙΨ|ΑΠΟΡΡΙΠΤ|ΑΠΟΡΡΙΦΘ|ΑΠΟΚΛΕΙΣΜ|ΑΠΟΚΛΕΙΕΤ|ΑΠΟΚΛΕΙΣΤ|ΜΗ\s+ΑΠΟΔΕΚΤ")
# An award verb with the bidder's name soon after it. Criteria and documents
# "of award" are not awards, and a new list or a rejection ends the reach.
_AWARD_VERB = re.compile(
    r"(?:ΚΑΤΑΚΥΡΩ(?:ΝΕΙ|ΝΕΤΑΙ|ΝΟΝΤΑΙ|ΝΟΥΜΕ|ΘΕΙ|ΘΟΥΝ|ΘΗΚ\w+)|(?<!ΚΡΙΤΗΡΙΟ )(?<!ΔΙΚΑΙΟΛΟΓΗΤΙΚΑ )(?<!ΔΙΚΑΙΟΛΟΓΗΤΙΚΩΝ )ΚΑΤΑΚΥΡΩΣΗ"
    r"|ΑΝΑΔΕΙΞΗ|ΑΝΑΔΕΙΚΝ\w+|ΑΝΑΔΕΙΧΘ\w+|ΑΝΑΘΕΣΗ|ΑΝΑΘΕΤΕΙ|ΑΝΑΘΕΤΟΥΜΕ|ΑΝΑΤΙΘΕΤΑΙ|ΜΕΙΟΔΟΤ\w+|ΠΡΟΣΩΡΙΝ(?:ΟΣ|ΟΥ|Ο|Η|ΗΣ)\s+ΑΝΑΔΟΧ\w+)"
)
_AWARD_REACH = 190
_AWARD_STOP = re.compile(rf"ΑΠΟΡΡΙΨ|ΑΠΟΡΡΙΠΤ|ΑΠΟΚΛΕΙ|{_SUBMITTED}")
_SENTENCE = re.compile(
    r"ΠΡΟΣΦΟΡΑ[ΣΝ]?\s+(?:ΠΟΥ\s+ΥΠΕΒΑΛΕ\s+)?(?:ΤΟΥ|ΤΗΣ|ΑΠΟ\s+ΤΟΝ|ΑΠΟ\s+ΤΗΝ|Ο|Η)\s+"
    r"(?:(?:ΣΥΜΜΕΤΕΧ|ΥΠΟΨΗΦΙ|ΠΡΟΣΩΡΙΝ|ΔΙΑΓΩΝΙΖΟΜΕΝ|ΠΡΟΣΦΕΡ)\w+\s+)*"
    r"(?:ΟΙΚΟΝΟΜΙΚ\w+\s+ΦΟΡΕ\w+|ΕΤΑΙΡ\w+|ΠΡΟΜΗΘΕΥΤ\w+|ΑΝΑΔΟΧ\w+|ΔΙΑΓΩΝΙΖΟΜΕΝ\w+|ΕΠΙΧΕΙΡΗΣ\w+)\s*:?\s*"
    r"(?:ΜΕ\s+(?:ΤΗΝ\s+)?ΕΠΩΝΥΜΙΑ\s*:?\s*)?"
)
_LETTERS = ("Α", "Β", "Γ", "Δ", "Ε", "ΣΤ", "Ζ", "Η", "Θ", "Ι")


def _clean_name(text: str, plain: str) -> str:
    """The company name at the start of a row, cut where its details begin."""
    start = len(plain) - len(plain.lstrip(" \t\n|.,:;·•*-–"))
    prefix = _NAME_PREFIX.match(plain, start) if start < len(plain) else None
    if prefix is None:
        prefix = _NAME_PREFIX.match(plain[start:])
        start += prefix.end() if prefix else 0
    else:
        start = prefix.end()
    body, body_plain = text[start:], plain[start:]
    quoted = re.match(r"\s*[«\"“”']+\s*([^»\"“”\n]{3,140}(?:\n[^»\"“”\n]{2,80})?)\s*[»\"“”]", body)
    if quoted:
        tail = _LEGAL_END.match(body_plain[quoted.end():].lstrip(" ,"))
        name = quoted.group(1) + (" " + body[quoted.end():].lstrip(" ,")[:tail.end()] if tail else "")
    else:
        end = _NAME_END.search(body_plain)
        name = body[: end.start()] if end else body
    name = re.sub(r"\s+", " ", name).strip(" ,.:;|«»\"“”'()[]-–·•*")
    return re.sub(r"\s*\($", "", name)


def has_legal_form(name: str) -> bool:
    return _LEGAL_END.search(plain_text(name)) is not None


def _plausible(name: str) -> bool:
    plain = plain_text(name)
    letters = sum(ch.isalpha() for ch in name)
    return (
        4 <= letters and len(name) <= 130 and len(name.split()) <= 16 and "%" not in name and ")" not in name
        and not _NOT_A_NAME.search(plain)
        and letters >= 0.6 * len(name.replace(" ", ""))
    )


def _item_start(plain: str, label: str, start: int, end: int) -> re.Match[str] | None:
    pattern = rf"(?:(?<=\n)|(?<=[:|•;])|(?<=\s\s))[ \t|]*\(?{label}(?:\s?[.)|°ο]+\s*|\s+)(?=[«\"“'(]?\s*[Α-ΩA-Z])"
    return re.compile(pattern).search(plain, start, end)


def _numbered_items(plain: str, start: int, stop: int) -> list[tuple[int, int]]:
    """(start, end) of items numbered 1, 2, 3… (or α, β, γ…) in sequence."""
    for labels in ([str(n) for n in range(1, MAX_ITEMS + 1)], list(_LETTERS)):
        first = _item_start(plain, labels[0], start, min(stop, start + 520))
        if first is None:
            continue
        starts = [first]
        for label in labels[1:]:
            following = _item_start(plain, label, starts[-1].end(), min(stop, starts[-1].end() + 520))
            if following is None:
                break
            starts.append(following)
        items = [(a.end(), b.start()) for a, b in zip(starts, starts[1:], strict=False)]
        tail = starts[-1].end()
        blank = re.compile(r"\n\s*\n").search(plain, tail, min(stop, tail + 320))
        items.append((tail, blank.start() if blank else min(stop, tail + 320)))
        return items
    return []


_BULLET = re.compile(r"(?<=\n)[ \t]*(•|·|▪|➢|►|-|–|\*|Ο(?=\s)|Κ\.(?=\s)|ΠΡΟΣΦΟΡΑ\s+(?:Ν[ΟO]\.?|ΑΡ\.?)?\s*\d+\s*:)\s*(?=[«\"“'(]?[Α-ΩA-Z])")


def _bulleted_items(plain: str, start: int, stop: int, count: int) -> list[tuple[int, int]]:
    """`count` consecutive lines that open with the same bullet."""
    first = _BULLET.search(plain, start, min(stop, start + 420))
    if first is None:
        return []
    kind = re.sub(r"\d+", "#", first.group(1))
    found = [first]
    while len(found) <= count:
        following = _BULLET.search(plain, found[-1].end(), min(stop, found[-1].end() + 260))
        if following is None or re.sub(r"\d+", "#", following.group(1)) != kind:
            break
        found.append(following)
    items = [(a.end(), b.start()) for a, b in zip(found, found[1:], strict=False)]
    tail = found[-1].end()
    line = plain.find("\n", tail)
    items.append((tail, min(stop, line if line > 0 else stop)))
    return items


_ROW = re.compile(r"\s*([Α-ΩA-Z«\"“][^\d|]{4,170}?)\s*[|\-–]?\s*(\d{5,7})(?:,\d)?(?!\d|\.\d{3})")


def _unnumbered_rows(plain: str, start: int, stop: int) -> list[tuple[int, int]]:
    """Rows that follow each other and each end in an ΕΣΗΔΗΣ offer number."""
    rows: list[tuple[int, int]] = []
    position = start
    while len(rows) < MAX_ITEMS:
        match = _ROW.match(plain, position, stop)
        if match is None:
            break
        rows.append((match.start(1), match.end()))
        position = match.end()
        rest = re.compile(r"[ \t]*(?:\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|[\d.:,€% ]+)?").match(plain, position, stop)
        position = rest.end() if rest else position
    return rows


@dataclass(frozen=True)
class _Document:
    text: str
    plain: str
    breaks: tuple[tuple[int, int], ...]  # (offset where the page starts, page number)

    def page_at(self, offset: int) -> int:
        page = self.breaks[0][1]
        for start, number in self.breaks:
            if start > offset:
                break
            page = number
        return page


def _join(pages: Iterable[tuple[int, str]]) -> _Document | None:
    parts: list[str] = []
    breaks: list[tuple[int, int]] = []
    length = 0
    for number, text in pages:
        # U+FFFE/U+00AD mark a word broken at a line end
        clean = re.sub("[￾­]\n?", "", text or "")
        breaks.append((length, number))
        parts.append(clean + "\n")
        length += len(clean) + 1
    if not length:
        return None
    text = "".join(parts)
    return _Document(text, plain_text(text), tuple(breaks))


def _trim(name: str) -> str:
    """Drop what OCR or the next column left after the legal form: row
    numbers, "Αριθμ Πρωτ", the start of the next paragraph."""
    plain = plain_text(name)
    ends = [match.end() for match in _LEGAL_END.finditer(plain)]
    if ends and re.match(r"\s*(?:\d|ΑΡΙΘ|ΟΜΑΔ|ΤΜΗΜ|ΑΠΟΔΟΧ|ΤΙΣ\b|ΤΟ\b|Α/Α|,|«)", plain[ends[-1]:]):
        name = name[: ends[-1]]
    return re.sub(r"\s+(?:\d{1,3}|(?:Αριθμ?|ΑΡΙΘΜ?)\.?\s+(?:Πρωτ|ΠΡΩΤ)\.?)$", "", name).strip(" ,.:;-–¨(")


def _mention(doc: _Document, start: int, end: int, basis: str, group: int) -> BidderMention | None:
    # "α) την υπ' αριθ. 20580 προσφορά της εταιρίας AXIVEN …": the name follows
    inner = _SENTENCE.search(doc.plain, start, end)
    if inner and inner.end() - start < 200:
        start = inner.end()
    segment, plain = doc.text[start:end], doc.plain[start:end]
    name = _trim(_clean_name(segment, plain))
    if not _plausible(name):
        return None
    afm_match = _AFM.search(plain)
    afm = afm_match.group(1) if afm_match and valid_greek_afm(afm_match.group(1)) else None
    return BidderMention(
        name=name, afm=afm, page=doc.page_at(start), basis=basis, group=group,
        quote=re.sub(r"\s+", " ", segment).strip()[:QUOTE_WIDTH],
        rejected=_REJECTED.search(plain) is not None and "ΔΕΝ ΑΠΟΡΡΙ" not in plain,
    )


def _lists(doc: _Document) -> list[BidderMention]:
    found: list[BidderMention] = []
    anchors = [(m, TABLE) for m in _TABLE_ANCHOR.finditer(doc.plain)]
    anchors += [(m, LIST) for m in _LIST_ANCHOR.finditer(doc.plain)]
    for match, basis in sorted(anchors, key=lambda pair: pair[0].start()):
        stop = min(len(doc.plain), match.end() + 6000)
        if _NOT_BIDDERS.search(doc.plain, max(0, match.start() - 40), min(stop, match.end() + 120)):
            continue
        items = _numbered_items(doc.plain, match.end(), stop)
        if not items and basis == TABLE:
            items = _unnumbered_rows(doc.plain, match.end(), stop)
        group = match.start() + 1
        mentions = [
            m for m in (_mention(doc, a, b, basis, group) for a, b in items) if m is not None
        ]
        # a list whose rows mostly are not names is a list of something else
        if not mentions or len(mentions) < 0.7 * len(items):
            continue
        if basis == LIST:
            # free-text lists: every row has to look like a company
            if not all(m.afm or has_legal_form(m.name) for m in mentions):
                continue
        found += mentions
    return found


def _counted(doc: _Document) -> list[BidderMention]:
    """Lists whose length matches the number of offers the text states."""
    found: list[BidderMention] = []
    for match in _COUNT_ANCHOR.finditer(doc.plain):
        count = _NUMBER_WORDS.get(match.group("word") or "") or int(match.group("digit") or 0)
        stop = min(len(doc.plain), match.end() + 420 * count)
        if count < 2 or _NOT_BIDDERS.search(doc.plain, max(0, match.start() - 60), match.end() + 60):
            continue
        for items in (_numbered_items(doc.plain, match.end(), stop), _bulleted_items(doc.plain, match.end(), stop, count)):
            if len(items) < count:
                continue
            rows = [
                _mention(doc, a, b, LIST, -(match.start() + 1)) for a, b in items[:count]
            ]
            if _ONLY_ONE.search(doc.plain, items[0][0], min(len(doc.plain), items[count - 1][1] + 160)):
                break  # companies named, but not all of them made an offer
            if all(rows) and len({row.name for row in rows if row}) == count:
                found += [row for row in rows if row]
                break
    return found


def _sentences(doc: _Document) -> list[BidderMention]:
    found: list[BidderMention] = []
    for match in _SENTENCE.finditer(doc.plain):
        start = match.end()
        window, window_plain = doc.text[start:start + 170], doc.plain[start:start + 170]
        quoted = re.match(r"[«\"“]\s*([^»\"”]{3,140})[»\"”]", window)
        if quoted:
            name, end = quoted.group(1), quoted.end()
            if not _AFM.search(window_plain[end:end + 40]) and not has_legal_form(name + " " + window[end:end + 12]):
                continue
        else:
            legal = _LEGAL_END.search(window_plain)
            if legal is None or re.search(r"[,.;:](?!\s?[Α-ΩA-Z]\s?\.)", window_plain[:legal.start()].replace(" & ", "")):
                continue
            name, end = window[: legal.end()], legal.end()
        name = _trim(re.sub(r"\s+", " ", name).strip(" ,.:;«»\"“”"))
        if not _plausible(name):
            continue
        afm_match = _AFM.search(window_plain[end:end + 45])
        before = doc.plain[max(0, match.start() - 60):match.start()]
        after = re.split(r"[.;\n]{1,2}\s", doc.plain[start + end:start + end + 60])[0]
        found.append(BidderMention(
            name=name, afm=afm_match.group(1) if afm_match and valid_greek_afm(afm_match.group(1)) else None,
            page=doc.page_at(match.start()), basis=SENTENCE,
            quote=re.sub(r"\s+", " ", doc.text[max(0, match.start() - 60):start + end + 20]).strip()[:QUOTE_WIDTH],
            rejected=(_REJECTED.search(before) is not None or _REJECTED.search(after) is not None) and "ΔΕΝ " not in before[-30:],
        ))
    return found


def _awarded_names(doc: _Document, names: Iterable[str]) -> set[str]:
    """Names the decision mentions right after an award verb. Meant to
    over-report: it only stops a tender from counting as one company's win."""
    tokens = {}
    for name in names:
        words = [w for w in re.findall(r"[Α-ΩA-Z]{4,}", plain_text(name)) if not _LEGAL_END.fullmatch(w)]
        if words:
            tokens[name] = max(words, key=len)
    found: set[str] = set()
    for verb in _AWARD_VERB.finditer(doc.plain):
        reach = doc.plain[verb.end():verb.end() + _AWARD_REACH]
        stop = _AWARD_STOP.search(reach)
        reach = reach[: stop.start()] if stop else reach
        found.update(name for name, token in tokens.items() if token in reach)
    return found


def extract_bidders(pages: Sequence[tuple[int, str]]) -> list[BidderMention]:
    """Every place the document names a company as having made an offer. The
    same bidder usually appears in several groups; the caller decides which
    groups describe this tender and merges names linked to one company."""
    doc = _join(pages)
    if doc is None:
        return []
    mentions = _lists(doc) + _counted(doc) + _sentences(doc)
    unique: dict[tuple[int, str, str | None, bool], BidderMention] = {}
    for mention in mentions:
        key = (mention.group, plain_text(mention.name), mention.afm, mention.rejected)
        unique.setdefault(key, mention)
    awarded = _awarded_names(doc, {mention.name for mention in unique.values()})
    return [replace(mention, awarded=mention.name in awarded) for mention in unique.values()]
