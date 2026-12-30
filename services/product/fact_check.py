"""A tender term checked against the company's confirmed facts.

The check decides only when every reading of the term gives the same answer:
"met" when the company passes even the strictest reading, "not met" when it
fails even the most lenient one. Anything else stays for the owner to
confirm, with what is missing. "Met" always cites a confirmed fact.

Covered: chamber or ΓΕΜΗ registration, turnover, ISO certificates,
guarantee limits and insurance. A threshold set as a share of the contract
value is worked out from the notice's budget, before and after VAT; it is
"not met" only when the document prints the same figure, because the base
may be one lot or exclude options. Experience and staff terms are settled
by the owner's confirmed matches (see `experience.py`).

Only turnover can be "not met": a partner or a third party's capacity is the
way to cover it. A certificate that lapses before the deadline or a bank
limit that is too low stays open with what to do: the company itself fixes
those, so the verdict must not send it looking for a partner.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from .proof import normalized

# The standard Greek VAT rate: the most a gross value can exceed the net.
STANDARD_VAT_FACTOR = Decimal("1.24")

MET, MISSING, PARTIAL, OPEN = "MET", "MISSING", "PARTIAL", "UNREVIEWED"
# Gaps a partner or a consortium can cover (as in the verdict).
_PARTNER_CAN_COVER = {"FINANCIAL", "TECHNICAL", "CERTIFICATE"}
# Terms read by the AI model carry this source; their amounts must appear on the cited page.
AI_READING = "AI_READING"
NO_AMOUNT = "Ο όρος δεν αναφέρει ποσό σε ευρώ."


@dataclass(frozen=True)
class FactCheck:
    status: str
    reason: str
    facts: tuple[int, ...] = ()
    action: str | None = None
    # Experience and staff terms: facts that may cover the term, for the
    # owner to confirm (`preselected` from their earlier matches), and the
    # match that settled it.
    candidates: tuple[int, ...] = ()
    preselected: tuple[int, ...] = ()
    match: int | None = None

    @property
    def decided(self) -> bool:
        return self.status != OPEN

    def as_dict(self) -> dict[str, Any]:
        return {"status": self.status, "reason": self.reason, "facts": list(self.facts), "action": self.action,
                "candidates": list(self.candidates), "preselected": list(self.preselected), "match": self.match}


@dataclass(frozen=True)
class Context:
    """What the check needs besides the term: the company's confirmed facts
    (each with `valid` through the submission deadline), the deadline, and
    the numbers printed on each cited page of the tender documents."""

    facts: list[dict[str, Any]]
    horizon: date
    page_numbers: dict[tuple[str, int], frozenset[Decimal]] = field(default_factory=dict)
    budget: Budget | None = None
    # The owner's confirmed matches of experience and staff terms to facts,
    # and this tender's buyer and CPV, for terms that point at its object.
    matches: list[dict[str, Any]] = field(default_factory=list)
    scope: tuple[str, ...] = ()
    # The tender's lots as the reading lists them (lots.Lot), and the most
    # one bidder may offer for: money terms may follow the lots chosen.
    lots: tuple[Any, ...] = ()
    max_lots: int | None = None


@dataclass(frozen=True)
class Budget:
    """The tender's value from its notice, before and after VAT, when known."""

    net: Decimal | None = None
    gross: Decimal | None = None


@dataclass(frozen=True)
class Limit:
    """The amount a term asks for: `high` under the strictest reading, `low`
    under the most lenient one, or None when a lenient reading could ask for
    less than anything known (one lot, the offer, the yearly value)."""

    high: Decimal
    low: Decimal | None
    basis: str = ""

    @property
    def fixed(self) -> bool:
        return self.low == self.high

    def text(self) -> str:
        figure = euros(self.high) if self.fixed else (
            f"έως {euros(self.high)}" if self.low is None else f"{euros(self.low)}–{euros(self.high)}")
        return figure + (f" ({self.basis})" if self.basis else "")


# --- reading the term ----------------------------------------------------------

_MONEY = re.compile(
    r"(?:€|EUR\s*)\s*(\d+(?:[.,]\d+)*)|(\d+(?:[.,]\d+)*)\s*(?:€|EUR\b|ΕΥΡΩ)"
)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
# A share or a multiple of a value: "200% της εκτιμώμενης αξίας", "το διπλάσιο".
_SHARE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:%|ΤΟΙΣ ΕΚΑΤΟ)")
_TIMES = re.compile(r"(\d+(?:[.,]\d+)?|ΔΥΟ|ΤΡΕΙΣ|ΤΕΣΣΕΡΙΣ|ΠΕΝΤΕ)\s*(?:\(\d+\)\s*)?ΦΟΡΕΣ")
_MULTIPLES = {"ΔΙΠΛΑΣΙ": 200, "ΤΡΙΠΛΑΣΙ": 300, "ΤΕΤΡΑΠΛΑΣΙ": 400}
_TIMES_WORDS = {"ΔΥΟ": 2, "ΤΡΕΙΣ": 3, "ΤΕΣΣΕΡΙΣ": 4, "ΠΕΝΤΕ": 5}
_EQUAL_TO_VALUE = re.compile(r"\bΙΣΟ[ΣΥ]?\s+(?:Ή\s+\w+\s+)?(?:ΜΕ|ΠΡΟΣ)\s+(?:ΤΗΝ|ΤΟΝ|ΤΟ)\s+"
                             r"(?:ΕΚΤΙΜΩΜΕΝΗ ΑΞΙΑ|ΠΡΟΥΠΟΛΟΓΙΣΜΟ|ΣΥΝΟΛΙΚΟ ΠΡΟΥΠΟΛΟΓΙΣΜΟ)")
# What a share is of: the contract value under one of its names.
_VALUE_WORD = re.compile(r"ΑΞΙΑ|ΠΡΟΥΠΟΛΟΓΙΣ|Π\s*/\s*Υ|ΔΑΠΑΝ|ΤΙΜΗΜΑ|ΣΥΜΒΑΣ|ΕΡΓΟΥ|ΠΡΟΜΗΘΕΙ|ΤΜΗΜΑ|ΟΜΑΔ|"
                         r"ΠΡΟΣΦΟΡ|ΠΡΟΣΦΕΡ|ΠΡΟΚΗΡΥΣΣ|ΔΙΑΓΩΝΙΣΜ|CONTRACT|VALUE|BUDGET")
_VAT = r"Φ\.?\s*Π\.?\s*Α\.?|VAT"
_NET = re.compile(rf"(?:ΧΩΡΙΣ|ΑΝΕΥ|ΕΚΤΟΣ|ΠΡΟ|ΠΛΕΟΝ|ΜΗ ΣΥΜΠΕΡΙΛΑΜΒΑΝΟΜΕΝΟΥ ΤΟΥ|ΜΗ ΣΥΜΠΕΡΙΛΑΜΒΑΝΟΜΕΝΟΥ)\s+(?:ΤΟΥ\s+)?(?:{_VAT})|"
                  r"EXCL\w*\s+VAT|ΕΚΤΙΜΩΜΕΝΗ\w*\s+ΑΞΙ")
_GROSS = re.compile(rf"(?<!ΜΗ )(?:ΣΥΜΠΕΡΙΛΑΜΒΑΝΟΜΕΝΟΥ|ΜΕ|ΣΥΝ)\s+(?:ΤΟΥ\s+|ΤΟΝ\s+)?(?:{_VAT})|INCL\w*\s+VAT")
_VALUE_NAMED = re.compile(r"ΕΚΤΙΜΩΜΕΝΗ\w*\s+ΑΞΙ|ΑΞΙΑΣ ΤΗΣ ΣΥΜΒΑΣΗΣ|ΠΡΟΥΠΟΛΟΓΙΣ|Π\s*/\s*Υ\b")
# Bases smaller than the whole contract: one lot, the offer, the yearly value.
_PART = re.compile(r"ΤΜΗΜΑ|\bΟΜΑΔ(?:Α|ΑΣ|ΩΝ|ΕΣ)\b|\bLOT|(?:ΤΗΣ|ΤΟΥ)\s+(?:ΟΙΚΟΝΟΜΙΚΗΣ\s+)?ΠΡΟΣΦΟΡΑΣ|"
                   r"ΠΡΟΣΦΕΡΘΕΙΣ|ΠΡΟΣΦΕΡΟΜΕΝ\w*\s+(?:ΤΙΜ|ΑΞΙ|ΠΟΣ)|"
                   r"ΕΤΗΣΙ\w*\s+(?:ΣΥΜΒΑΤΙΚ\w*\s+)?(?:ΠΡΟΥΠΟΛΟΓΙΣ|ΑΞΙΑ|ΤΙΜΗΜΑ|ΔΑΠΑΝ)")
# Wordings this check cannot work out.
_UNCLEAR_SHARE = re.compile(r"(?<![\d.,])\d+\s*/\s*\d+(?![\d.,])|\bΗΜΙΣΥ|\bΜΙΣΟ\b|ΠΟΛΛΑΠΛΑΣΙ")
# A value with options or extensions may be larger than the notice's.
_OPTIONS = re.compile(r"ΠΡΟΑΙΡΕΣ|ΠΑΡΑΤΑΣ")
_YEAR = re.compile(r"(?<!\d)(20\d\d)(?!\d)")
# Turnover asked per year or on average, or as a total of several years.
_PER_YEAR = re.compile(r"ΕΤΗΣΙ|\bΜΕΣΟ[ΣΥΝ]?\b|\bΜΕΣΟ ΟΡΟ|ΑΝΑ (?:ΕΤΟΣ|ΧΡΗΣΗ)|ΚΑΘΕ (?:ΕΤΟΣ|ΧΡΗΣΗ)|ANNUAL|AVERAGE|PER YEAR")
_TOTAL = re.compile(r"ΣΥΝΟΛΙΚ|ΣΩΡΕΥΤΙΚ|ΑΘΡΟΙΣΜ|\bΣΥΝΟΛΟ|TOTAL|CUMULATIVE")
_COUNT_WORDS = {"ΜΙΑΣ": 1, "ΜΙΑ": 1, "ΔΥΟ": 2, "ΤΡΕΙΣ": 3, "ΤΡΙΩΝ": 3, "ΤΕΣΣΕΡ": 4, "ΠΕΝΤΕ": 5}
# A registration in force, and the words that say it is not.
_ACTIVE = re.compile(r"\bΕΝΕΡΓ(?:Η|ΟΣ|Ο)\b|\bACTIVE\b")
_INACTIVE = re.compile(r"ΑΝΕΝΕΡΓ|INACTIVE|ΔΙΑΓΡΑ|\bΛΥΣΗ|\bΛΥΘΕΙΣ|ΠΤΩΧΕΥ|ΕΚΚΑΘΑΡΙΣ|ΑΝΑΣΤΟΛ|DEREGIST|DISSOLV|SUSPEND|"
                       r"LIQUIDAT|BANKRUPT|CLOSED")
_STANDARD = re.compile(r"ISO(?:\s*/\s*IEC)?\s*(\d{4,5})(?:-\d+)?(?:\s*:\s*(\d{4}))?")


def to_decimal(text: str) -> Decimal | None:
    """A Greek or English amount: 400.000,00 / 400,000.00 / 400000."""
    value = re.sub(r"[.,](?=\d{3}(?:[.,]|$))", "", text).replace(",", ".")
    if value.count(".") > 1:
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def numbers_on_page(text: str) -> frozenset[Decimal]:
    """Every number printed on a page, to check that an amount comes from the document."""
    found = set()
    for match in _NUMBER.findall(text or ""):
        value = to_decimal(match)
        if value is not None:
            found.add(value)
    return frozenset(found)


def _text(term: dict[str, Any]) -> str:
    return normalized(" ".join(
        str(term.get(key) or "") for key in ("title", "description", "threshold", "source_excerpt")
    ))


def _topic(term: dict[str, Any], text: str) -> str | None:
    kind = term.get("kind")
    if kind in {"TURNOVER", "CERTIFICATE", "REGISTRATION", "GUARANTEE", "INSURANCE"}:
        return kind
    if kind:
        return None
    if term.get("requirement_type") == "CERTIFICATE" or re.search(r"\bISO\b", text):
        return "CERTIFICATE"
    for topic, pattern in (
        ("TURNOVER", r"TURNOVER|ΚΥΚΛΟ[ΣΥ]? ΕΡΓΑΣΙ"),
        ("GUARANTEE", r"GUARANTEE|ΕΓΓΥΗΤΙΚ|ΕΓΓΥΗΣ"),
        ("INSURANCE", r"INSURANCE|ΑΣΦΑΛΙΣΤΗΡΙ|ΑΣΦΑΛΙΣΗ"),
        ("REGISTRATION", r"ΕΠΙΜΕΛΗΤΗΡΙ|ΕΠΑΓΓΕΛΜΑΤΙΚΟ ΜΗΤΡΩΟ|ΕΜΠΟΡΙΚΟ ΜΗΤΡΩΟ|ΓΕΜΗ"),
    ):
        if re.search(pattern, text):
            return topic
    return None


def _shares(text: str) -> set[Decimal] | None:
    """The percentages of a value the term names, or None when one of them
    is not clearly of the contract value. A VAT rate is not a share."""
    tied: set[Decimal] = set()
    loose: set[Decimal] = set()
    for match in _SHARE.finditer(text):
        if re.search(rf"(?:{_VAT})\s*\(?\s*$", text[max(0, match.start() - 8):match.start()]):
            continue
        value = to_decimal(match.group(1))
        if value is None or value <= 0:
            return None
        # "200% της εκτιμώμενης αξίας": the value is named within a few words,
        # before anything else ("30% του κύκλου εργασιών από συμβάσεις" is not).
        following = " ".join(text[match.end():].split()[:5])
        named = _VALUE_WORD.search(following)
        (tied if named and "ΚΥΚΛΟ" not in following[:named.start()] else loose).add(value)
    for match in _TIMES.finditer(text):
        times = _TIMES_WORDS.get(match.group(1)) or to_decimal(match.group(1))
        if times:
            tied.add(Decimal(times) * 100)
    for word, value in _MULTIPLES.items():
        if word in text:
            tied.add(Decimal(value))
    if loose - tied:
        return None
    if not tied and _EQUAL_TO_VALUE.search(text):
        tied.add(Decimal(100))
    return tied


def _stated(term: dict[str, Any], text: str, context: Context) -> tuple[set[Decimal], set[Decimal]]:
    """The euro amounts the term states: those printed on the cited page, and
    those an AI reading gives that the page does not show."""
    amounts = {value for pre, post in _MONEY.findall(text) if (value := to_decimal(pre or post)) is not None}
    if term.get("source") != AI_READING:
        return amounts, set()
    page = context.page_numbers.get((str(term.get("evidence_document_id")), term.get("evidence_page")), frozenset())
    return {a for a in amounts if a in page}, {a for a in amounts if a not in page}


def _bases(text: str, budget: Budget) -> tuple[list[tuple[Decimal, str]], Decimal, Decimal]:
    """The contract values a reading could mean, with the highest and the
    lowest. Without a stated VAT basis, both count."""
    net_words, gross_words = bool(_NET.search(text)), bool(_GROSS.search(text))
    net_high = budget.net or budget.gross
    net_low = budget.net or (budget.gross / STANDARD_VAT_FACTOR if budget.gross else None)
    gross_high = budget.gross or (budget.net * STANDARD_VAT_FACTOR if budget.net else None)
    gross_low = budget.gross or budget.net
    readings = []
    if net_words or not gross_words:
        readings += [(net_high, "χωρίς ΦΠΑ"), (net_low, "χωρίς ΦΠΑ")]
    if gross_words or not net_words:
        readings += [(gross_high, "με ΦΠΑ"), (gross_low, "με ΦΠΑ")]
    values = [(value, label) for value, label in readings if value]
    return values, max(v for v, _ in values), min(v for v, _ in values)


def _limit_of(term: dict[str, Any], text: str, context: Context) -> tuple[Limit | None, str | None]:
    """The amount the term asks for, or why it cannot be worked out."""
    shares = _shares(text)
    on_page, off_page = _stated(term, text, context)
    if shares is None or (not shares and _UNCLEAR_SHARE.search(text)) \
            or (shares and _OPTIONS.search(text) and not on_page | off_page):
        return None, "Ο όρος ορίζει το ποσό με τρόπο που δεν υπολογίζεται αυτόματα· επιβεβαιώστε το."
    part = bool(_PART.search(text))
    if not shares:
        if not on_page and not off_page:
            return None, NO_AMOUNT
        if len(on_page | off_page) > 1:
            return None, "Ο όρος αναφέρει περισσότερα από ένα ποσά· επιβεβαιώστε ποιο ισχύει."
        if off_page:
            return None, "Το ποσό δεν βρέθηκε στη σελίδα της διακήρυξης· επιβεβαιώστε το."
        if part:
            return None, "Το όριο αφορά ένα τμήμα· αν δώσετε προσφορά για περισσότερα, συνήθως αθροίζεται. Επιβεβαιώστε το."
        amount = next(iter(on_page))
        # The value is named without a share: the amount may be the value
        # itself, so it is not a floor for the lenient reading.
        return Limit(amount, None if _VALUE_NAMED.search(text) else amount), None
    budget = context.budget
    # Without the notice's value a printed figure may be the value itself, not the limit.
    if budget is None or not (budget.net or budget.gross):
        return None, "Το όριο ορίζεται ως ποσοστό της αξίας, αλλά δεν βρέθηκε ο προϋπολογισμός· επιβεβαιώστε το."
    values, top, bottom = _bases(text, budget)
    top_share = max(shares)
    high = (top_share * top / 100).quantize(Decimal("0.01"))
    label = next(lab for v, lab in values if v == top)
    basis = f"{_percent(top_share)} της αξίας {euros(top)} {label}"
    stated = on_page | off_page
    computed = {(share * value / 100).quantize(Decimal("0.01")) for share in shares for value, _ in values}
    bases = {value for value, _ in values}
    # A stated amount is a threshold unless it is the contract value quoted.
    thresholds = {a for a in stated if _near(a, computed) or not _near(a, bases)}
    if thresholds and max(thresholds) > high:
        high, basis = max(thresholds), "το ποσό της διακήρυξης"
    # The lenient reading counts only when the document gives the figure the
    # notice gives: then the base is the whole contract, as the notice says.
    page = context.page_numbers.get((str(term.get("evidence_document_id")), term.get("evidence_page")), frozenset())
    confirmed = all(_near(a, computed) or _near(a, bases) for a in stated) and (
        any(_near(a, computed) for a in stated) or bool(computed & page))
    # A term that adds or leaves out options may have another base than the
    # notice's value, which may include them: never "not met" from it.
    low = (min(shares) * bottom / 100).quantize(Decimal("0.01")) \
        if confirmed and not part and not _OPTIONS.search(text) else None
    return Limit(high, low, basis), None


def _near(amount: Decimal, pool: set[Decimal]) -> bool:
    """Equal up to rounding: a euro, or half a percent."""
    return any(abs(amount - other) <= max(Decimal(1), amount / 200) for other in pool)


def _percent(value: Decimal) -> str:
    return f"{value.normalize():f}".replace(".", ",") + "%"


def euros(value: Decimal | float | int) -> str:
    return f"{Decimal(value):,.0f}".replace(",", ".") + " €"


def _date(value: date | str) -> date:
    return date.fromisoformat(value) if isinstance(value, str) else value


def _day(value: date | str | None) -> str:
    return "—" if value is None else f"{_date(value):%d/%m/%Y}"


def _facts(context: Context, category: str) -> list[dict[str, Any]]:
    return [fact for fact in context.facts if fact.get("category") == category]


def _gap(term: dict[str, Any]) -> str:
    """Not met. A gap on an eligibility term would rule the company out with
    no way back; the check reports it as an action instead."""
    return MISSING if term.get("requirement_type") in _PARTNER_CAN_COVER else PARTIAL


# --- the checks -------------------------------------------------------------------

def _registration(term: dict[str, Any], text: str, context: Context) -> FactCheck | None:
    if not re.search(r"ΕΠΙΜΕΛΗΤΗΡΙ|ΕΠΑΓΓΕΛΜΑΤΙΚΟ ΜΗΤΡΩΟ|ΕΜΠΟΡΙΚΟ ΜΗΤΡΩΟ|ΓΕΜΗ", text):
        return None
    for special in re.finditer(
        r"ΜΗΤΕ|ΜΕΕΠ|\bΜΕΚ\b|ΜΗΤΡΩΟ ΜΕΛΕΤΗΤ|ΕΡΓΟΛΗΠΤ|ΜΗΤΡΩΟ ΚΑΤΑΣΚΕΥΑΣΤ|ΜΗΤΡΩΟ ΠΑΡΟΧ|ΕΙΔΙΚΟ ΜΗΤΡΩΟ|ΑΔΕΙΑ", text
    ):
        # "... στο Επιμελητήριο ή στο Μητρώο Κατασκευαστών ..." offers it as an alternative.
        if not re.search(r"\bΗ\s+(?:ΣΤΟ|ΣΤΑ|ΣΤΗΝ|ΣΕ)\s+(?:\w+\s+){0,2}$", text[max(0, special.start() - 40):special.start()]):
            return FactCheck(OPEN, "Ζητείται ειδικό μητρώο ή άδεια· επιβεβαιώστε το.")
    if re.search(r"ΣΥΝΑΦ", text):
        return FactCheck(OPEN, "Ζητείται δραστηριότητα συναφής με το αντικείμενο· ελέγξτε τους ΚΑΔ σας.")
    for fact in _facts(context, "REGISTRATION"):
        label = normalized(f"{fact.get('title', '')} {fact.get('value', '')}")
        if fact.get("valid") and re.search(r"ΓΕΜΗ|ΕΠΙΜΕΛΗΤΗΡΙ", label) and _ACTIVE.search(label) \
                and not _INACTIVE.search(label):
            return FactCheck(
                MET, f"Ενεργή εγγραφή στο ΓΕΜΗ από {_day(fact.get('valid_from'))}.", (fact["seq"],),
            )
    return FactCheck(OPEN, "Επιβεβαιώστε την εγγραφή στο ΓΕΜΗ στα στοιχεία της εταιρείας.")


def _window(text: str, horizon: date) -> list[int]:
    """Every year a reading of the term could ask for. A term that names as
    many consecutive recent years as it counts ("2023–2025", "three years")
    asks for those. Otherwise: at least the last three closed years, or the
    three before them if the latest statement is not out yet, plus any year
    the term names. A wider window only makes the check decide less often,
    never wrongly."""
    last = horizon.year - 1
    counts = [int(n) for n in re.findall(r"\((\d)\)\s*(?:\w+\s+){0,3}(?:ΧΡΗΣ|ΕΤ[ΗΩ])", text)]
    counts += [value for word, value in _COUNT_WORDS.items()
               if re.search(word + r"\w*\s+(?:\(\d\)\s+)?(?:\w+\s+){0,2}(?:ΧΡΗΣ|ΕΤ[ΗΩ]|ΟΙΚΟΝΟΜΙΚ|ΔΙΑΧΕΙΡΙΣΤΙΚ)", text)]
    count = max(counts, default=3)
    stated = sorted({int(year) for year in _YEAR.findall(text) if last - 8 <= int(year) <= last + 1})
    if stated and stated[-1] - stated[0] + 1 == count and stated[-1] >= last - 1 and len(set(counts)) <= 1:
        return list(range(stated[0], stated[-1] + 1))
    years = set(range(last - max(count, 3), last + 1))
    if stated:
        years |= set(range(stated[0], stated[-1] + 1))
    return sorted(years)


def _turnover(term: dict[str, Any], text: str, context: Context) -> FactCheck:
    limit, why = _limit_of(term, text, context)
    if limit is None:
        return FactCheck(OPEN, why or "")
    return turnover_against(term, text, context, limit)


def turnover_against(term: dict[str, Any], text: str, context: Context, limit: Limit) -> FactCheck:
    """The confirmed turnover against an amount already worked out (also one
    lot or a combination of lots, services/product/lots.py)."""
    years = _window(text, context.horizon)
    by_year: dict[int, list[dict[str, Any]]] = {}
    for fact in _facts(context, "TURNOVER"):
        if fact.get("amount_eur") is not None and fact.get("period_year") in years:
            by_year.setdefault(fact["period_year"], []).append(fact)
    missing = [year for year in years if year not in by_year]
    used = tuple(fact["seq"] for year in years for fact in by_year.get(year, []))
    amounts = [Decimal(str(fact["amount_eur"])) for facts in by_year.values() for fact in facts]
    span = f"{years[0]}–{years[-1]}"
    # The most lenient reading: the best year when the term asks per year or
    # on average, otherwise the total of all the years it could mean.
    per_year = bool(_PER_YEAR.search(text)) and not _TOTAL.search(text)
    lenient = max(amounts, default=Decimal(0)) if per_year else sum(amounts, Decimal(0))
    if amounts and limit.low is not None and lenient < limit.low and not missing:
        figure = f"έως {euros(lenient)} τον χρόνο" if per_year else f"συνολικά {euros(lenient)}"
        return FactCheck(
            _gap(term), f"Κύκλος εργασιών {span}: {figure}, κάτω από το όριο {limit.text()}.",
            used, "Χρειάζεται ένωση ή στήριξη σε τρίτο με τον κύκλο εργασιών που λείπει.",
        )
    if missing:
        return FactCheck(OPEN, "Λείπει ο κύκλος εργασιών για: " + ", ".join(map(str, missing))
                         + ". Προσθέστε τον στα στοιχεία της εταιρείας.")
    if re.search(r"ΕΙΔΙΚ", text):
        return FactCheck(OPEN, f"Ζητείται ειδικός κύκλος εργασιών (στο αντικείμενο)· ο γενικός είναι "
                               f"{euros(min(amounts))}–{euros(max(amounts))}. Επιβεβαιώστε τον ειδικό.")
    if min(amounts) >= limit.high:
        return FactCheck(
            MET, f"Κύκλος εργασιών {span}: τουλάχιστον {euros(min(amounts))} κάθε χρόνο, πάνω από το όριο "
                 f"{limit.text()}.", used,
        )
    if limit.fixed:
        return FactCheck(OPEN, f"Ο κύκλος εργασιών {span} περνά το όριο {limit.text()} μόνο σε κάποια έτη· "
                               "ελέγξτε αν ο όρος ζητά μέσο όρο και ποια έτη.")
    return FactCheck(OPEN, f"Ο κύκλος εργασιών {span} ({euros(min(amounts))}–{euros(max(amounts))}) δεν περνά το "
                           f"όριο σε κάθε ανάγνωση: {limit.text()}. Επιβεβαιώστε ποια αξία ισχύει "
                           "(με ή χωρίς ΦΠΑ, ολόκληρη η σύμβαση ή τμήμα).", used)


def _standards(text: str) -> dict[str, int | None]:
    found: dict[str, int | None] = {}
    for number, version in _STANDARD.findall(text):
        found[number] = max(found.get(number) or 0, int(version) if version else 0) or None
    return found


def _certificate(term: dict[str, Any], text: str, context: Context) -> FactCheck | None:
    wanted = _standards(text)
    if not wanted:
        return None
    if re.search(r"ΚΑΤΑΣΚΕΥΑΣΤ|ΠΡΟΣΦΕΡΟΜΕΝ|ΠΡΟΙΟΝ|ΥΠΕΡΓΟΛΑΒ", text):
        return FactCheck(OPEN, "Αφορά τον κατασκευαστή, το προϊόν ή υπεργολάβο, όχι μόνο την εταιρεία σας.")
    used: list[int] = []
    expired: list[dict[str, Any]] = []
    absent: list[str] = []
    for number, version in wanted.items():
        matching = []
        for fact in _facts(context, "CERTIFICATE"):
            held = _standards(normalized(f"{fact.get('title', '')} {fact.get('value', '')}"))
            if number in held and not (version and held[number] and held[number] < version):
                matching.append(fact)
        valid = [fact for fact in matching if fact.get("valid")]
        ending = [fact for fact in matching if fact.get("expires") and _date(fact["expires"]) < context.horizon]
        if valid:
            used.append(valid[0]["seq"])
        elif ending:
            expired.append(dict(max(ending, key=lambda fact: str(fact["expires"])), standard=number))
        else:
            absent.append(f"ISO {number}" + (f":{version}" if version else ""))
    if absent or expired:
        names = absent + [f"ISO {fact['standard']} (λήγει {_day(fact.get('expires'))}, πριν από την προθεσμία "
                          f"{_day(context.horizon)})" for fact in expired]
        return FactCheck(
            OPEN, "Δεν έχετε καταχωρίσει σε ισχύ: " + ", ".join(names) + ".",
            tuple(used) + tuple(fact["seq"] for fact in expired),
            "Ανανεώστε το πριν από την υποβολή και καταχωρίστε το νέο." if expired and not absent
            else "Καταχωρίστε το πιστοποιητικό στα στοιχεία της εταιρείας, αν το έχετε.",
        )
    if re.search(r"ΑΝΤΙΚΕΙΜΕΝΟ|ΠΕΔΙΟ ΕΦΑΡΜΟΓΗΣ|SCOPE", text):
        return FactCheck(OPEN, "Έχετε το πιστοποιητικό· ελέγξτε ότι το πεδίο του καλύπτει το αντικείμενο.",
                         tuple(used))
    names = ", ".join(f"ISO {number}" for number in wanted)
    return FactCheck(MET, f"{names} σε ισχύ μέχρι την προθεσμία.", tuple(used))


_LIMIT_NAMES = {
    "GUARANTEE": ("το όριο εγγυητικών επιστολών", "Το όριο εγγυητικών επιστολών"),
    "INSURANCE": ("την ασφαλιστική κάλυψη", "Η ασφαλιστική κάλυψη"),
}


def _limit(term: dict[str, Any], text: str, context: Context, category: str) -> FactCheck:
    """A guarantee or insurance: the bank limit or the cover against the stated amount."""
    limit, why = _limit_of(term, text, context)
    if limit is None:
        return FactCheck(OPEN, why or "")
    return capacity_against(context, category, limit)


def capacity_against(context: Context, category: str, limit: Limit) -> FactCheck:
    """The bank's guarantee limit or the insurance cover against an amount
    already worked out. Never "not met": the owner can raise either."""
    object_name, subject = _LIMIT_NAMES[category]
    amount = limit.high
    facts = [fact for fact in _facts(context, category) if fact.get("amount_eur") is not None]
    if not facts:
        return FactCheck(OPEN, f"Ζητούνται {limit.text()}. Καταχωρίστε {object_name} στα στοιχεία της εταιρείας.")
    valid = [fact for fact in facts if fact.get("valid")]
    best = max(valid, key=lambda fact: Decimal(str(fact["amount_eur"])), default=None)
    if best is None:
        latest = max(facts, key=lambda fact: str(fact.get("expires") or ""))
        return FactCheck(OPEN, f"{subject} λήγει στις {_day(latest.get('expires'))}, πριν από την προθεσμία.",
                         (latest["seq"],), "Ανανεώστε την πριν από την υποβολή και καταχωρίστε τη νέα.")
    have = Decimal(str(best["amount_eur"]))
    if have >= amount:
        return FactCheck(MET, f"{subject}: {euros(have)}, αρκεί για τα {limit.text()}.", (best["seq"],))
    return FactCheck(OPEN, f"{subject}: {euros(have)}, λιγότερα από τα {limit.text()} που ζητούνται.",
                     (best["seq"],), "Αυξήστε το όριο ή την κάλυψη πριν από την υποβολή.")


def check_term(term: dict[str, Any], context: Context) -> FactCheck | None:
    """None: the facts register has nothing to say about this kind of term."""
    if term.get("kind") in {"EXPERIENCE", "STAFF"}:
        from .experience import check_experience

        return check_experience(term, context)
    text = _text(term)
    topic = _topic(term, text)
    if topic == "REGISTRATION":
        return _registration(term, text, context)
    if topic == "TURNOVER":
        return _turnover(term, text, context)
    if topic == "CERTIFICATE":
        return _certificate(term, text, context)
    if topic in {"GUARANTEE", "INSURANCE"}:
        return _limit(term, text, context, topic)
    return None
