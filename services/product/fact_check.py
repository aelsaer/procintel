"""A tender term checked against the company's confirmed facts.

The check decides only when every reading of the term gives the same answer:
"met" when the company passes even the strictest reading, "not met" when it
fails even the most lenient one. Anything else stays for the owner to
confirm, with what is missing. "Met" always cites a confirmed fact.

Covered: chamber or ΓΕΜΗ registration, turnover with a stated amount, ISO
certificates, guarantee limits and insurance. Thresholds set as a share of
the contract value or per lot are left for the owner; so are experience,
staff and other terms, which need judgement.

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

MET, MISSING, PARTIAL, OPEN = "MET", "MISSING", "PARTIAL", "UNREVIEWED"
# Gaps a partner or a consortium can cover (as in the verdict).
_PARTNER_CAN_COVER = {"FINANCIAL", "TECHNICAL", "CERTIFICATE"}
# Terms read by the AI model carry this source; their amounts must appear on the cited page.
AI_READING = "AI_READING"


@dataclass(frozen=True)
class FactCheck:
    status: str
    reason: str
    facts: tuple[int, ...] = ()
    action: str | None = None

    @property
    def decided(self) -> bool:
        return self.status != OPEN

    def as_dict(self) -> dict[str, Any]:
        return {"status": self.status, "reason": self.reason, "facts": list(self.facts), "action": self.action}


@dataclass(frozen=True)
class Context:
    """What the check needs besides the term: the company's confirmed facts
    (each with `valid` through the submission deadline), the deadline, and
    the numbers printed on each cited page of the tender documents."""

    facts: list[dict[str, Any]]
    horizon: date
    page_numbers: dict[tuple[str, int], frozenset[Decimal]] = field(default_factory=dict)


# --- reading the term ----------------------------------------------------------

_MONEY = re.compile(
    r"(?:€|EUR\s*)\s*(\d+(?:[.,]\d+)*)|(\d+(?:[.,]\d+)*)\s*(?:€|EUR\b|ΕΥΡΩ)"
)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
# A share of the contract value, a multiple, or a per-lot figure: the amount
# depends on which value and which lots, so it is left for the owner.
_RELATIVE = re.compile(
    r"%|ΤΟΙΣ ΕΚΑΤΟ|ΠΟΣΟΣΤ|ΔΙΠΛΑΣΙ|ΤΡΙΠΛΑΣΙ|ΦΟΡΕΣ|ΕΚΤΙΜΩΜΕΝΗΣ ΑΞΙΑΣ|ΑΞΙΑΣ ΤΗΣ ΣΥΜΒΑΣΗΣ|"
    r"ΠΡΟΥΠΟΛΟΓΙΣ|ΤΜΗΜΑ"
)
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


def _amount(term: dict[str, Any], text: str, context: Context) -> tuple[Decimal | None, str | None]:
    """The one stated amount, or why there is none to use."""
    if _RELATIVE.search(text):
        return None, "Το όριο ορίζεται σε σχέση με την αξία της σύμβασης ή ανά τμήμα· επιβεβαιώστε το."
    amounts = {value for pre, post in _MONEY.findall(text) if (value := to_decimal(pre or post)) is not None}
    if not amounts:
        return None, "Ο όρος δεν αναφέρει ποσό σε ευρώ."
    if len(amounts) > 1:
        return None, "Ο όρος αναφέρει περισσότερα από ένα ποσά· επιβεβαιώστε ποιο ισχύει."
    amount = amounts.pop()
    if term.get("source") == AI_READING:
        page = (str(term.get("evidence_document_id")), term.get("evidence_page"))
        if amount not in context.page_numbers.get(page, frozenset()):
            return None, "Το ποσό δεν βρέθηκε στη σελίδα της διακήρυξης· επιβεβαιώστε το."
    return amount, None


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
    threshold, why = _amount(term, text, context)
    if threshold is None:
        return FactCheck(OPEN, why or "")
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
    if amounts and lenient < threshold and not missing:
        figure = f"έως {euros(lenient)} τον χρόνο" if per_year else f"συνολικά {euros(lenient)}"
        return FactCheck(
            _gap(term), f"Κύκλος εργασιών {span}: {figure}, κάτω από το όριο {euros(threshold)}.",
            used, "Χρειάζεται ένωση ή στήριξη σε τρίτο με τον κύκλο εργασιών που λείπει.",
        )
    if missing:
        return FactCheck(OPEN, "Λείπει ο κύκλος εργασιών για: " + ", ".join(map(str, missing))
                         + ". Προσθέστε τον στα στοιχεία της εταιρείας.")
    if re.search(r"ΕΙΔΙΚ", text):
        return FactCheck(OPEN, f"Ζητείται ειδικός κύκλος εργασιών (στο αντικείμενο)· ο γενικός είναι "
                               f"{euros(min(amounts))}–{euros(max(amounts))}. Επιβεβαιώστε τον ειδικό.")
    if min(amounts) >= threshold:
        return FactCheck(
            MET, f"Κύκλος εργασιών {span}: τουλάχιστον {euros(min(amounts))} κάθε χρόνο, πάνω από το όριο "
                 f"{euros(threshold)}.", used,
        )
    return FactCheck(OPEN, f"Ο κύκλος εργασιών {span} περνά το όριο {euros(threshold)} μόνο σε κάποια έτη· "
                           "ελέγξτε αν ο όρος ζητά μέσο όρο και ποια έτη.")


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
    object_name, subject = _LIMIT_NAMES[category]
    amount, why = _amount(term, text, context)
    if amount is None:
        return FactCheck(OPEN, why or "")
    facts = [fact for fact in _facts(context, category) if fact.get("amount_eur") is not None]
    if not facts:
        return FactCheck(OPEN, f"Καταχωρίστε {object_name} στα στοιχεία της εταιρείας.")
    valid = [fact for fact in facts if fact.get("valid")]
    best = max(valid, key=lambda fact: Decimal(str(fact["amount_eur"])), default=None)
    if best is None:
        latest = max(facts, key=lambda fact: str(fact.get("expires") or ""))
        return FactCheck(OPEN, f"{subject} λήγει στις {_day(latest.get('expires'))}, πριν από την προθεσμία.",
                         (latest["seq"],), "Ανανεώστε την πριν από την υποβολή και καταχωρίστε τη νέα.")
    have = Decimal(str(best["amount_eur"]))
    if have >= amount:
        return FactCheck(MET, f"{subject}: {euros(have)}, αρκεί για τα {euros(amount)}.", (best["seq"],))
    return FactCheck(OPEN, f"{subject}: {euros(have)}, λιγότερα από τα {euros(amount)} που ζητούνται.",
                     (best["seq"],), "Αυξήστε το όριο ή την κάλυψη πριν από την υποβολή.")


def check_term(term: dict[str, Any], context: Context) -> FactCheck | None:
    """None: the facts register has nothing to say about this kind of term."""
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
