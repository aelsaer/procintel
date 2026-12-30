"""Experience and staff terms, settled by the owner's confirmed matches.

An experience or staff term needs judgement the tool cannot make alone: is
this project "similar", does this person fit the role? The owner answers
once, by picking the register facts (reference projects, staff) that cover
the term. The answer is kept as a match: the term's words, without the
count, the period, the amount and the years of experience, and the facts.

The same term is then settled by the match while its facts stay confirmed
and in force. A later term, in another tender or another notice version, is
settled by it when its words are among the match's words and carry most of
them: it asks for nothing the owner has not judged. The count, the period,
the amount and the years of experience are checked again against the facts,
under the strictest reading, because they change from tender to tender.

Anything else stays open, with the facts most likely to cover the term for
the owner to confirm. Nothing here makes a term "not met": the company may
have projects or people that are not in the register yet.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from .fact_check import (
    MET,
    NO_AMOUNT,
    OPEN,
    STANDARD_VAT_FACTOR,
    Context,
    FactCheck,
    Limit,
    _MONEY,
    _SHARE,
    _limit_of,
    _text,
    euros,
)
from .proof import normalized

KINDS = {"EXPERIENCE", "STAFF"}
# Register facts that can cover these terms.
CATEGORIES = {"REFERENCE", "STAFF"}
MAX_CANDIDATES = 8
# A later term reuses a match when its words are among the match's words and
# carry at least this share of them: the same requirement, worded a little shorter.
REUSE_SHARE = 0.6
# An earlier match on a term this close preselects its facts for the owner.
SIMILAR = 0.4
# Without a stated period, public contracts law asks for the last three years.
DEFAULT_YEARS = 3

_NUMBERS = {
    "ΕΝΑ": 1, "ΕΝΟΣ": 1, "ΜΙΑ": 1, "ΜΙΑΣ": 1, "ΔΥΟ": 2, "ΤΡΕΙΣ": 3, "ΤΡΙΑ": 3, "ΤΡΙΩΝ": 3,
    "ΤΕΣΣΕΡΙΣ": 4, "ΤΕΣΣΕΡΑ": 4, "ΤΕΣΣΑΡΩΝ": 4, "ΠΕΝΤΕ": 5, "ΕΞΙ": 6, "ΕΠΤΑ": 7, "ΟΚΤΩ": 8, "ΔΕΚΑ": 10,
}
_NUMBER = r"\d{1,2}|" + "|".join(sorted(_NUMBERS, key=len, reverse=True))
# "τουλάχιστον τρεις (3) συμβάσεις", "1 ή 2 έργα", "ένα όμοιο ή ισοδύναμο έργο": the number only.
_COUNT = re.compile(
    rf"(?<![\d.,\w])({_NUMBER})(?:\s*\(\d{{1,2}}\))?(?:\s*(?:Η|ΕΩΣ|-|–)\s*({_NUMBER})(?:\s*\(\d{{1,2}}\))?)?"
    r"(?=\s+(?:[^\W\d_]+\s+){0,3}?(?:ΣΥΜΒΑΣ|ΕΡΓ(?:Α|Ο|ΩΝ)\b|ΒΕΒΑΙΩΣ|ΠΑΡΑΔΟΣ|ΑΝΑΘΕΣ|ΠΡΟΓΡΑΜΜΑΤ))"
)
# The period: "τελευταία τριετία", "τα τρία (3) τελευταία έτη", "πενταετία".
_PERIOD_WORDS = {"ΔΙΕΤΙ": 2, "ΤΡΙΕΤΙ": 3, "3ΕΤΙ": 3, "3-ΕΤΙ": 3, "ΤΕΤΡΑΕΤΙ": 4, "ΠΕΝΤΑΕΤΙ": 5, "5ΕΤΙ": 5,
                 "ΔΕΚΑΕΤΙ": 10}
_PERIOD = re.compile(
    r"(?:(?:ΤΗΝ|ΤΗΣ|ΚΑΤΑ ΤΗΝ|ΕΝΤΟΣ ΤΗΣ|ΜΕΣΑ ΣΤΗΝ)\s+)?(?:ΤΕΛΕΥΤΑΙ\w*|ΠΡΟΗΓΟΥΜΕΝ\w*)?\s*"
    r"(?:ΔΙΕΤΙ|ΤΡΙΕΤΙ|3-?ΕΤΙ|ΤΕΤΡΑΕΤΙ|ΠΕΝΤΑΕΤΙ|5ΕΤΙ|ΔΕΚΑΕΤΙ)\w*|"
    rf"(?:(?:ΤΑ|ΤΩΝ|ΚΑΤΑ ΤΑ)\s+)?(?:(?:ΤΕΛΕΥΤΑΙ\w*|ΠΡΟΗΓΟΥΜΕΝ\w*)\s+({_NUMBER})|({_NUMBER})\s*(?:\(\d+\)\s*)?"
    r"(?:ΤΕΛΕΥΤΑΙ\w*|ΠΡΟΗΓΟΥΜΕΝ\w*))\s*(?:\(\d+\)\s*)?(?:ΕΤ\w*|ΧΡΟΝ\w*|ΧΡΗΣ\w*)"
)
_SINCE = re.compile(r"ΑΠΟ\s+(\d{1,2})[./](\d{1,2})[./](20\d\d)")
_YEAR = re.compile(r"(?<![\d.,])(20\d\d)(?![\d.,])")
_CUMULATIVE = re.compile(r"ΑΘΡΟΙΣΤΙΚ|ΣΩΡΕΥΤΙΚ|ΣΥΝΟΛΙΚ|\bΣΥΝΟΛΟ|ΣΥΝΟΛΙΚΑ|CUMULATIVE|TOTAL")
# Years of experience of a person: "5 έτη", "10ετή", "15ετ.", "πενταετή".
_EXPERIENCE_WORDS = {"ΔΙΕΤ": 2, "ΤΡΙΕΤ": 3, "ΤΕΤΡΑΕΤ": 4, "ΠΕΝΤΑΕΤ": 5, "ΕΞΑΕΤ": 6, "ΕΠΤΑΕΤ": 7, "ΟΚΤΑΕΤ": 8,
                     "ΔΕΚΑΕΤ": 10, "ΔΩΔΕΚΑΕΤ": 12, "ΔΕΚΑΠΕΝΤΑΕΤ": 15, "ΕΙΚΟΣΑΕΤ": 20}
_EXPERIENCE_YEARS = re.compile(
    r"(?<![\d.,])(\d{1,2})\s*(?:\(\d{1,2}\)\s*)?(?:ΕΤΗ|ΕΤΩΝ|ΕΤΟΣ|ΕΤΟΥΣ|ΕΤΗΣ|ΧΡΟΝΙΑ|ΧΡΟΝΩΝ)\b|"
    r"(?<![\d.,])(\d{1,2})\s*ΕΤ(?:Η|ΗΣ|ΟΥΣ|ΕΣ|ΙΑ|Ω|\.|\b)|"
    r"\b(" + "|".join(sorted(_EXPERIENCE_WORDS, key=len, reverse=True)) + r")(?:Η|ΗΣ|ΟΥΣ|ΕΣ|Ω)\b"
)

# Wordings that point at the tender's own object.
_RELATIVE_SUBJECT = re.compile(
    r"ΑΝΤΙΚΕΙΜΕΝ\w*\s+(?:ΤΗΣ|ΤΟΥ)\s+(?:ΠΑΡΟΥΣ|ΣΥΜΒΑΣ|ΔΙΑΓΩΝΙΣΜ|ΕΡΓΟΥ|ΔΙΑΚΗΡΥΞ|ΠΡΟΚΗΡΥΞ|ΠΡΟΜΗΘΕΙ|ΥΠΗΡΕΣΙ)|"
    r"ΣΥΝΑΦ|ΑΝΤΙΣΤΟΙΧ|ΠΑΡΟΜΟΙ|\bΟΜΟΙ|ΙΣΟΔΥΝΑΜ|ΠΑΡΑΠΛΗΣΙ|ΟΜΟΕΙΔ|ΙΔΙΑΣ ΦΥΣΗΣ|ΠΡΟΚΗΡΥΣΣΟΜΕΝ|ΤΗΣ ΠΑΡΟΥΣΑΣ|"
    r"ΣΤΟ ΑΝΤΙΚΕΙΜΕΝΟ|SIMILAR"
)

_STOPWORDS = {
    "ΝΑ", "ΤΟ", "ΤΗ", "ΤΗΝ", "ΤΟΝ", "ΤΗΣ", "ΤΟΥ", "ΤΩΝ", "ΤΙΣ", "ΤΑ", "ΟΙ", "Ο", "Η", "ΚΑΙ", "ΜΕ", "ΣΕ",
    "ΣΤΟ", "ΣΤΗ", "ΣΤΗΝ", "ΣΤΑ", "ΣΤΙΣ", "ΣΤΟΥΣ", "ΣΤΟΝ", "ΣΤΗΣ", "ΣΤΟΥ", "ΓΙΑ", "ΑΠΟ", "ΩΣ", "ΠΟΥ", "ΟΠΟΥ",
    "ΚΑΤΑ", "ΜΕΤΑ", "ΠΡΙΝ", "ΕΩΣ", "ΕΝΤΟΣ", "ΜΕΣΑ", "ΤΟΥΛΑΧΙΣΤΟΝ", "ΕΛΑΧΙΣΤΟΝ", "ΚΑΤ", "ΑΝΑ", "ΠΡΕΠΕΙ",
    "ΑΠΑΙΤΕΙΤΑΙ", "ΑΠΑΙΤΟΥΝΤΑΙ", "ΕΧΟΥΝ", "ΕΧΕΙ", "ΔΙΑΘΕΤΕΙ", "ΔΙΑΘΕΤΟΥΝ", "ΕΚΤΕΛΕΣΕΙ", "ΟΛΟΚΛΗΡΩΣΕΙ",
    "ΥΛΟΠΟΙΗΣΕΙ", "ΕΠΙΤΥΧΩΣ", "ΠΡΟΣΦΕΡΩΝ", "ΠΡΟΣΦΕΡΟΝΤΕΣ", "ΥΠΟΨΗΦΙΟΣ", "ΥΠΟΨΗΦΙΟΙ", "ΤΕΛΕΥΤΑΙΑ",
    "ΤΕΛΕΥΤΑΙΑΣ", "ΤΕΛΕΥΤΑΙΩΝ", "ΤΕΛΕΥΤΑΙΑ", "ΕΤΗ", "ΕΤΩΝ", "ΕΤΟΣ", "ΧΡΟΝΙΑ", "ΗΤΟΙ", "ΔΗΛΑΔΗ", "ΙΣΗ",
    "ΙΣΟ", "ΙΣΟΣ", "ΙΣΗΣ", "ΑΞΙΑΣ", "ΜΕΓΑΛΥΤΕΡΗ", "ΑΝΩΤΕΡΗ", "ΑΝΩ", "ΠΛΕΟΝ", "ΧΩΡΙΣ", "ΠΡΟ", "ΦΠΑ",
    "ΣΥΜΠΕΡΙΛΑΜΒΑΝΟΜΕΝΟΥ", "ΑΥΤΩΝ", "ΑΥΤΑ", "ΕΙΝΑΙ", "ΘΑ", "ΟΠΩΣ", "ΕΠΙΣΗΣ", "ΕΚΑΣΤΗ", "ΚΑΘΕΜΙΑ",
    "ΚΑΘΕ", "ΕΥΡΩ", "EUR",
}
_ENDINGS = ("ΟΥΣ", "ΕΩΝ", "ΕΙΣ", "ΩΝ", "ΕΣ", "ΟΣ", "ΟΥ", "ΗΣ", "ΑΣ", "ΟΙ", "ΑΙ", "ΕΙ", "Α", "Ο", "Η", "Ε", "Ι",
            "Υ", "Ω")


def _stem(word: str) -> str:
    """A Greek word without its inflection, so that "συμβάσεις" and "σύμβαση" are one word."""
    if word.isdigit():
        return word
    for ending in _ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            word = word[: -len(ending)]
            break
    return word[:7]


_STOP_STEMS = {_stem(word) for word in _STOPWORDS}
# How an experience term states its amount: checked again with the amount.
_AMOUNT_STEMS = {_stem(word) for word in (
    "ΑΘΡΟΙΣΤΙΚΗΣ", "ΑΘΡΟΙΣΤΙΚΑ", "ΑΘΡΟΙΣΤΙΚΟΥ", "ΣΥΝΟΛΙΚΗΣ", "ΣΥΝΟΛΙΚΑ", "ΣΥΝΟΛΙΚΟΥ", "ΣΩΡΕΥΤΙΚΗΣ",
    "ΣΩΡΕΥΤΙΚΑ", "ΕΚΤΙΜΩΜΕΝΗΣ", "ΑΞΙΑ", "ΑΞΙΑΣ", "ΠΡΟΥΠΟΛΟΓΙΣΜΟΥ", "ΠΡΟΥΠΟΛΟΓΙΣΜΟ", "ΤΙΜΗΜΑ", "ΤΙΜΗΜΑΤΟΣ",
    "ΣΥΜΒΑΤΙΚΗΣ", "ΣΥΜΒΑΤΙΚΗ", "ΣΥΜΒΑΤΙΚΟΥ", "ΚΑΘΕΜΙΑ", "ΚΑΘΕΝΑ", "ΕΚΑΣΤΗ", "ΕΚΑΣΤΟ", "ΜΕΜΟΝΩΜΕΝΗΣ",
    "ΜΕΜΟΝΩΜΕΝΑ", "ΥΨΟΥΣ", "ΠΟΣΟΥ",
)}


def words(text: str, drop: set[str] | frozenset[str] = frozenset()) -> frozenset[str]:
    return frozenset(
        stem for token in re.findall(r"[^\W_]+", text)
        if (len(stem := _stem(token)) >= 2 or stem.isdigit()) and stem not in _STOP_STEMS and stem not in drop
    )


def _number(value: str | None) -> int | None:
    if not value:
        return None
    return int(value) if value.isdigit() else _NUMBERS.get(value)


def _years_figures(text: str) -> set[int]:
    found = set()
    for digits, short, word in _EXPERIENCE_YEARS.findall(text):
        value = int(digits or short) if (digits or short) else _EXPERIENCE_WORDS.get(word)
        if value:
            found.add(value)
    return found


@dataclass(frozen=True)
class Requirement:
    """What a term asks for that is checked against the facts every time,
    under its strictest reading."""

    count: int
    since: date
    limit: Limit | None
    # Why the amount cannot be worked out, when it cannot.
    limit_problem: str | None
    cumulative: bool
    # A person's years of experience, when the term names exactly one figure.
    years: int | None


def requirement(term: dict[str, Any], context: Context) -> Requirement:
    text = _text(term)
    horizon = context.horizon
    periods = [_number(a or b) for a, b in _PERIOD.findall(text)]
    periods += [value for word, value in _PERIOD_WORDS.items() if word in text]
    starts = [_years_before(horizon, period) for period in periods if period]
    if (since := _SINCE.search(text)):
        day, month, year = map(int, since.groups())
        try:
            starts.append(date(year, month, day))
        except ValueError:
            pass
    stated = [int(year) for year in _YEAR.findall(text) if horizon.year - 15 <= int(year) <= horizon.year]
    if stated:
        starts.append(date(min(stated), 1, 1))
    if not starts:
        starts.append(_years_before(horizon, DEFAULT_YEARS))
    without_periods = _PERIOD.sub(" ", text)
    counts = [value for pair in _COUNT.findall(without_periods) for item in pair if (value := _number(item))]
    limit, problem = _limit_of(term, text, context)
    years = _years_figures(text) if term.get("kind") == "STAFF" else set()
    return Requirement(
        count=max(counts, default=1),
        # The strictest reading: the latest start any wording could mean.
        since=max(starts),
        limit=limit,
        limit_problem=None if problem == NO_AMOUNT else problem,
        cumulative=bool(_CUMULATIVE.search(text)),
        years=next(iter(years)) if len(years) == 1 else None,
    )


def _years_before(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year - years)
    except ValueError:  # 29 February
        return day.replace(year=day.year - years, day=28)


def subject(term: dict[str, Any], scope: tuple[str, ...] = ()) -> frozenset[str]:
    """The term's words that need the owner's judgement. An experience term
    leaves out the count, the period and the amount; a staff term a single
    years-of-experience figure. Those are checked against the facts each
    time; every other number stays a word, so a match is reused only for
    the same figure. A term that points at this tender's own object
    ("similar to the subject of the contract") also carries the tender's
    `scope`, its buyer and CPV: the same words mean the same only there."""
    text = normalized(" ".join(str(term.get(key) or "") for key in ("description", "threshold")).strip()
                      or str(term.get("title") or ""))
    relative = bool(_RELATIVE_SUBJECT.search(_text(term)))
    drop: set[str] = set()
    if term.get("kind") == "EXPERIENCE":
        for pattern in (_PERIOD, _MONEY, _SHARE, _SINCE, _YEAR):
            text = pattern.sub(" ", text)
        text = _COUNT.sub(" ", text)
        drop = _AMOUNT_STEMS
    elif term.get("kind") == "STAFF" and len(_years_figures(_text(term))) == 1:
        text = _EXPERIENCE_YEARS.sub(" ", text)
    return words(text, drop) | (frozenset(scope) if relative else frozenset())


def _label(fact: dict[str, Any]) -> str:
    title = str(fact.get("title") or "")
    return f"«{title if len(title) <= 60 else title[:59].rstrip() + '…'}» (#{fact['seq']})"


def _day(value: date | str) -> date:
    return date.fromisoformat(value) if isinstance(value, str) else value


def _joint(fact: dict[str, Any]) -> bool:
    return bool(re.search(r"ΕΝΩΣ|ΚΟΙΝΟΠΡΑΞ|ΜΕΛΟΣ|CONSORTI|JOINT", normalized(fact.get("role") or "")))


def _worth(fact: dict[str, Any]) -> Decimal | None:
    """The company's part of a reference's value, before VAT at the least.
    None when unknown: no value, or a joint contract without the share."""
    if fact.get("amount_eur") is None or (_joint(fact) and fact.get("share_pct") is None):
        return None
    value = Decimal(str(fact["amount_eur"]))
    if re.search(r"ΜΕ ΦΠΑ|ΣΥΜΠΕΡΙΛΑΜΒΑΝΟΜΕΝΟΥ ΦΠΑ", normalized(fact.get("value") or "")):
        value = value / STANDARD_VAT_FACTOR
    if fact.get("share_pct") is not None:
        value = value * Decimal(str(fact["share_pct"])) / 100
    return value


def _shortfall(kind: str, facts: list[dict[str, Any]], need: Requirement, horizon: date) -> str | None:
    """Why the facts do not pass the count, period, amount and years of the
    term, or None when they do."""
    references = [fact for fact in facts if fact["category"] == "REFERENCE"]
    staff = [fact for fact in facts if fact["category"] == "STAFF"]
    # Only references carry a count, a completion and a value to check
    # again; only staff carry years of experience.
    if kind == "EXPERIENCE" and not references:
        return "Ο όρος ζητά έργα· επιλέξτε ποια τον καλύπτουν."
    if kind == "STAFF" and not staff:
        return "Ο όρος ζητά στελέχη· επιλέξτε ποια τον καλύπτουν."
    if kind == "EXPERIENCE":
        if need.limit_problem:
            return need.limit_problem
        notes = []
        counted = []
        for fact in references:
            if not fact.get("completed_on"):
                notes.append(f"{_label(fact)} δεν έχει ημερομηνία ολοκλήρωσης")
            elif not need.since <= _day(fact["completed_on"]) <= horizon:
                notes.append(f"{_label(fact)} ολοκληρώθηκε {_day(fact['completed_on']):%d/%m/%Y}")
            else:
                counted.append(fact)
        wanted = f"{need.count} {'έργο' if need.count == 1 else 'έργα'} ολοκληρωμένα από {need.since:%d/%m/%Y}"
        if need.limit is not None:
            worth = {fact["seq"]: _worth(fact) for fact in counted}
            notes += [f"{_label(fact)}: " + ("δηλώστε το ποσοστό σας στην ένωση" if _joint(fact) and fact.get(
                "amount_eur") is not None else "δεν έχει αξία") for fact in counted if worth[fact["seq"]] is None]
            counted = [fact for fact in counted if worth[fact["seq"]] is not None]
            high = need.limit.high
            if need.cumulative:
                wanted += f", συνολικής αξίας {euros(high)}"
                if sum((worth[fact["seq"]] for fact in counted), Decimal(0)) < high:
                    counted = []
            else:
                wanted += f", αξίας {euros(high)} το καθένα"
                counted = [fact for fact in counted if worth[fact["seq"]] >= high]
        if len(counted) < need.count:
            return (f"Ζητούνται {wanted}· τα επιβεβαιωμένα πληρούν {len(counted)}."
                    + (" " + "· ".join(notes) + "." if notes else ""))
    if kind == "STAFF" and need.years is not None:
        short = [fact for fact in staff if fact.get("experience_years") is None
                 or fact["experience_years"] < need.years]
        if short:
            return (f"Ζητούνται {need.years} έτη εμπειρίας· "
                    + ", ".join(f"{_label(fact)}: {fact.get('experience_years') or 'χωρίς'} έτη" for fact in short)
                    + ".")
    return None


def _reusable(these: frozenset[str], match: dict[str, Any]) -> bool:
    earlier = set(match["subject"])
    return len(these) >= 2 and these <= earlier and len(these) >= REUSE_SHARE * len(earlier)


def _similarity(these: frozenset[str], other: set[str] | frozenset[str]) -> float:
    union = these | other
    return len(these & other) / len(union) if union else 0.0


def _suggest(kind: str, these: frozenset[str], context: Context, usable: dict[int, dict[str, Any]]
             ) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """The facts most likely to cover the term, and those of the owner's
    closest earlier match."""
    preferred = "REFERENCE" if kind == "EXPERIENCE" else "STAFF"
    best = max(
        (match for match in context.matches if match["kind"] == kind),
        key=lambda match: _similarity(these, set(match["subject"])), default=None,
    )
    preselected = tuple(
        seq for seq in (best["facts"] if best and _similarity(these, set(best["subject"])) >= SIMILAR else ())
        if seq in usable
    )

    def score(fact: dict[str, Any]) -> tuple[int, int, int]:
        own = words(normalized(" ".join(str(fact.get(key) or "") for key in ("title", "value", "role"))))
        return (len(these & own) + 3 * (fact["seq"] in preselected), fact["category"] == preferred, fact["seq"])

    ranked = sorted(usable.values(), key=score, reverse=True)
    picked = [fact["seq"] for fact in ranked if fact["category"] == preferred or score(fact)[0] > 0]
    return tuple(picked[:MAX_CANDIDATES]), preselected


def check_experience(term: dict[str, Any], context: Context) -> FactCheck | None:
    kind = term.get("kind")
    if kind not in KINDS:
        return None
    usable = {fact["seq"]: fact for fact in context.facts
              if fact.get("category") in CATEGORIES and fact.get("valid")}
    these = subject(term, context.scope)
    candidates, preselected = _suggest(kind, these, context, usable)
    key = term.get("term")
    newest = sorted(context.matches, key=lambda match: str(match.get("confirmed_at") or ""), reverse=True)
    problem = None
    # The owner's answer on this very term decides it while its facts hold.
    for match in newest:
        if match["kind"] != kind or not key or match["term_key"] != key:
            continue
        lapsed = [seq for seq in match["facts"] if seq not in usable]
        if not lapsed:
            facts = [usable[seq] for seq in match["facts"]]
            return FactCheck(MET, "Επιβεβαιώσατε ότι τον καλύπτουν: " + ", ".join(map(_label, facts)) + ".",
                             tuple(match["facts"]), match=match["seq"])
        problem = problem or (f"Επιβεβαιώσατε στοιχεία που δεν ισχύουν πια (#{', #'.join(map(str, lapsed))})· "
                              "επιλέξτε ξανά ποια καλύπτουν τον όρο.")
    # An earlier answer on a term in the same words, with the figures checked again.
    need = None
    for match in newest:
        if match["kind"] != kind or match["term_key"] == key or not _reusable(these, match):
            continue
        facts = [usable[seq] for seq in match["facts"] if seq in usable]
        if not facts:
            continue
        need = need or requirement(term, context)
        short = _shortfall(kind, facts, need, context.horizon)
        if short is None:
            when = match.get("confirmed_at")
            day = f" στις {_day(str(when)[:10]):%d/%m/%Y}" if when else ""
            return FactCheck(
                MET, f"Ίδιος όρος με αυτόν που επιβεβαιώσατε{day}: " + ", ".join(map(_label, facts)) + ".",
                tuple(fact["seq"] for fact in facts), match=match["seq"],
            )
        problem = problem or f"Ίδιος όρος με αυτόν που επιβεβαιώσατε, αλλά: {short}"
    if problem:
        return FactCheck(OPEN, problem, candidates=candidates, preselected=preselected)
    if not usable:
        return FactCheck(OPEN, "Καταχωρίστε έργα και στελέχη στα στοιχεία της εταιρείας· μετά επιλέξτε εδώ ποια "
                               "καλύπτουν τον όρο.")
    what = "έργα" if kind == "EXPERIENCE" else "στελέχη"
    return FactCheck(OPEN, f"Επιλέξτε ποια {what} τον καλύπτουν· η επιλογή σας ισχύει και σε άλλους διαγωνισμούς "
                           "με τον ίδιο όρο.", candidates=candidates, preselected=preselected)
