"""Which lots can the company bid for with its confirmed facts?

A tender in lots often sets its money thresholds against the lots a bidder
chooses: twice the value of the chosen lots in turnover, a guarantee for each
lot that adds up. Each lot can pass on its own while two together fail.

The reader lists the lots with their values (kept only when a page it read
prints them) and says, for each turnover, guarantee and insurance term, which
lots it is about and how its amount follows the lots chosen (`LOT_RULES` in
the reader):

  SAME          one amount whatever is chosen;
  SHARE         a share or multiple of the chosen lots' value;
  PER_LOT_SUM   an amount per lot, added up for several;
  PER_LOT       an amount per lot, nothing said about several.

The wording overrules the label when it ties a share to the lots' value
("100% του προϋπολογισμού του τμήματος"). Terms written once per lot ("Για το
Τμήμα 1: 240.000 €") are taken together, per kind, for the lots chosen.

Every combination is checked with the same turnover and bank-limit checks as
the whole tender (fact_check), and like them decides only when every reading
of the term agrees. Several lots' amounts or values are added up to say
"met"; to say "not met" only when the term counts the lots together ("των
τμημάτων", "αθροιστικά"), else the largest counts.

The tender as a whole: a money term is met when some combination meets every
such term, not met when no lot can be bid for on its own and the term is one
reason, and open otherwise. The sentence says which lots: "Τμήμα 1 ή Τμήμα 2,
όχι και τα δύο".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from itertools import combinations as subsets
from typing import Any

from .fact_check import (
    _OPTIONS,
    _VALUE_NAMED,
    MET,
    OPEN,
    Budget,
    Context,
    FactCheck,
    Limit,
    _bases,
    _percent,
    _shares,
    _stated,
    _text,
    _topic,
    capacity_against,
    euros,
    turnover_against,
)
from .proof import normalized

LOT_KINDS = frozenset({"TURNOVER", "GUARANTEE", "INSURANCE"})
RULES = ("SAME", "SHARE", "PER_LOT_SUM", "PER_LOT")
# 2^10 - 1 combinations at most; with more lots, each alone and all together.
MAX_COMBINED = 10

_LOT_WORD = re.compile(r"^(?:ΤΜΗΜΑ(?:ΤΟΣ)?|ΟΜΑΔ(?:Α|ΑΣ)|ΠΑΡΤΙΔ(?:Α|ΑΣ)|ΥΠΟΕΡΓΟ|LOT|GROUP)\b\.?")
_LATIN = str.maketrans("ABEZHIKMNOPTYX", "ΑΒΕΖΗΙΚΜΝΟΡΤΥΧ")
# Words that add per-lot amounts up when several lots are chosen.
_SUMMED = re.compile(r"ΑΘΡΟΙΣΜ|ΑΘΡΟΙΣΤΙΚ|ΣΩΡΕΥΤΙΚ|ΠΡΟΣΤΙΘΕ|ΑΝΤΙΣΤΟΙΧΑ ΠΡΟΣΑΥΞ|ΣΥΝΟΛΟ ΤΩΝ|ΣΥΝΟΛΙΚΗ ΑΞΙΑ ΤΩΝ ΤΜΗΜΑΤ")
# One amount that might still be per lot.
_PER_LOT = re.compile(r"ΑΝΑ ΤΜΗΜΑ|ΓΙΑ ΚΑΘΕ ΤΜΗΜΑ|ΓΙΑ ΤΟ ΤΜΗΜΑ|ΑΝΑ ΟΜΑΔΑ|ΓΙΑ ΚΑΘΕ ΟΜΑΔΑ|ΓΙΑ ΤΗΝ ΟΜΑΔΑ")
# A share of something other than the lots' estimated value.
_OTHER_BASE = re.compile(r"(?:ΤΗΣ|ΤΟΥ)\s+(?:ΟΙΚΟΝΟΜΙΚΗΣ\s+)?ΠΡΟΣΦΟΡΑΣ|ΠΡΟΣΦΕΡΘΕΙΣ|ΠΡΟΣΦΕΡΟΜΕΝ\w*\s+(?:ΤΙΜ|ΑΞΙ|ΠΟΣ)|"
                         r"ΕΤΗΣΙ\w*\s+(?:ΣΥΜΒΑΤΙΚ\w*\s+)?(?:ΠΡΟΥΠΟΛΟΓΙΣ|ΑΞΙΑ|ΤΙΜΗΜΑ|ΔΑΠΑΝ)")
# A combination's status: met, not met, or open (to confirm). The facts
# check calls "open" UNREVIEWED; a combination says OPEN.
NOT_MET = "NOT_MET"
UNSURE = "OPEN"
# A term about one lot the company cannot cover, when it can bid for others.
NOT_APPLICABLE = "NOT_APPLICABLE"


def lot_key(text: Any) -> str:
    """ "Τμήμα 1", "ΤΜΗΜΑ 1:", "LOT-0001", "1" -> "1"; "Ομάδα Α", "A" -> "Α"."""
    value = normalized(str(text or "")).strip()
    value = _LOT_WORD.sub("", value).strip(" .:-#()[]º°")
    value = re.sub(r"^(?:ΝΟ|N[OΟ])\.?\s*(?=\d)", "", value).strip(" .:-#")
    if value.isdigit():
        value = value.lstrip("0") or "0"
    return value.translate(_LATIN)


def _money(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    return amount if amount > 0 else None


@dataclass(frozen=True)
class Lot:
    id: str
    key: str
    title: str | None = None
    net: Decimal | None = None
    gross: Decimal | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, "net": self.net, "gross": self.gross}


def lots_of(listed: list[dict[str, Any]] | None) -> tuple[Lot, ...]:
    """The reading's lots. Two lots that read the same are no plan."""
    lots = tuple(
        Lot(id=str(item["id"]), key=lot_key(item["id"]), title=item.get("title"),
            net=_money(item.get("value_net")), gross=_money(item.get("value_gross")))
        for item in listed or [] if str(item.get("id") or "").strip()
    )
    keys = [lot.key for lot in lots]
    return lots if len(lots) >= 2 and len(set(keys)) == len(keys) and all(keys) else ()


@dataclass(frozen=True)
class Combination:
    lots: tuple[str, ...]
    status: str  # MET, NOT_MET or OPEN
    reasons: tuple[str, ...] = ()
    net: Decimal | None = None
    gross: Decimal | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"lots": list(self.lots), "status": self.status, "reasons": list(self.reasons),
                "net": self.net, "gross": self.gross}


@dataclass(frozen=True)
class LotPlan:
    lots: tuple[Lot, ...]
    max_lots: int | None
    combinations: tuple[Combination, ...]
    sentence: str
    # Each money term's status for the tender as a whole, by term key.
    term_checks: dict[str, FactCheck] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"lots": [lot.as_dict() for lot in self.lots], "max_lots": self.max_lots,
                "combinations": [combo.as_dict() for combo in self.combinations], "sentence": self.sentence}


def names(lots: list[Lot] | tuple[Lot, ...]) -> str:
    """ "Τμήμα 1", "Τμήματα 1 και 2", "Τμήματα 1, 2 και 3" """
    ids = [lot.id if lot.key == lot.id else lot.key for lot in lots]
    if len(ids) == 1:
        return f"Τμήμα {ids[0]}"
    return "Τμήματα " + ", ".join(ids[:-1]) + f" και {ids[-1]}"


# A share tied to the lots' value: "100% του προϋπολογισμού του τμήματος",
# "2% της εκτιμώμενης αξίας, χωρίς ΦΠΑ, της/των ομάδας/ων".
_OF_LOTS = re.compile(r"(?:ΑΞΙ|ΠΡΟΥΠΟΛΟΓΙΣ)\w*(?:\s+\S+){0,5}?\s+(?:ΤΟΥ|ΤΗΣ|ΤΩΝ)\s+(?:\S+\s+){0,2}?"
                      r"(?:ΤΜΗΜΑΤ|ΟΜΑΔ|ΠΑΡΤΙΔ)")
# The chosen lots counted together: "των τμημάτων", "της/των ομάδας/ων",
# "αθροιστικά". Without such words, "100% του προϋπολογισμού του τμήματος"
# may mean each lot on its own.
_TOGETHER = re.compile(r"\bΤΩΝ\s+(?:\S+\s+){0,2}?(?:ΤΜΗΜΑΤΩΝ|ΟΜΑΔΩΝ|ΠΑΡΤΙΔΩΝ)|"
                       r"(?:ΤΜΗΜΑΤΟΣ|ΟΜΑΔΑΣ|ΠΑΡΤΙΔΑΣ)\s*/\s*Ω?Ν|" + _SUMMED.pattern)
UNCLEAR = "Ο όρος ορίζει το ποσό με τρόπο που δεν υπολογίζεται αυτόματα· επιβεβαιώστε το."
NO_SINGLE_AMOUNT = "Ο όρος δεν δίνει ένα ποσό που να βρέθηκε στη διακήρυξη· επιβεβαιώστε το."


def _rule(term: dict[str, Any], text: str) -> str | None:
    """How the term's amount follows the lots chosen: the reader's label,
    unless the wording ties a share to the lots' value."""
    rule = term.get("lot_rule")
    if rule in ("PER_LOT", "PER_LOT_SUM") and term.get("lot_amounts"):
        return rule
    if _shares(text) and _OF_LOTS.search(text):
        return "SHARE"
    return rule if rule in RULES else None


def _own_lot(term: dict[str, Any], lots: tuple[Lot, ...]) -> Lot | None:
    """The one lot a term is about ("Για το Τμήμα 1: ..."), when it names one the tender has."""
    wanted = {lot_key(lot) for lot in term.get("lots") or []}
    if len(wanted) != 1:
        return None
    return next((lot for lot in lots if lot.key in wanted), None)


def is_lot_term(term: dict[str, Any], lots: tuple[Lot, ...] = ()) -> bool:
    """A turnover, guarantee or insurance term whose amount follows the lots
    chosen, or that is about one lot."""
    if term.get("kind") not in LOT_KINDS:
        return False
    return _rule(term, _text(term)) is not None or _own_lot(term, lots) is not None


def _applies(term: dict[str, Any], chosen: tuple[Lot, ...], lots: tuple[Lot, ...]) -> tuple[Lot, ...] | None:
    """The chosen lots the term asks about; None when it names lots the tender does not have."""
    wanted = {lot_key(lot) for lot in term.get("lots") or []}
    if not wanted:
        return chosen
    if not wanted <= {lot.key for lot in lots}:
        return None
    return tuple(lot for lot in chosen if lot.key in wanted)


def _amounts(term: dict[str, Any]) -> dict[str, Decimal]:
    amounts: dict[str, Decimal] = {}
    for entry in term.get("lot_amounts") or []:
        amount = _money(entry.get("amount"))
        if amount is not None:
            amounts[lot_key(entry.get("lot"))] = amount
    return amounts


def limit_for(term: dict[str, Any], text: str, chosen: tuple[Lot, ...],
              context: Context) -> tuple[Limit | None, str | None]:
    """The amount the term asks of these lots, under its strictest and most lenient readings."""
    rule = _rule(term, text)
    if rule == "SHARE":
        shares = _shares(text)
        if not shares:
            return None, "Ο όρος δεν δίνει καθαρά ποσοστό της αξίας των τμημάτων· επιβεβαιώστε το."
        unknown = [lot for lot in chosen if lot.net is None and lot.gross is None]
        if unknown:
            return None, f"Δεν βρέθηκε στη διακήρυξη η αξία για: {names(unknown)}."
        # Each lot's highest and lowest reading (with or without VAT): some
        # lots may give only one of the two values.
        tops, bottoms, labels = [], [], set()
        for lot in chosen:
            values, high_value, low_value = _bases(text, Budget(net=lot.net, gross=lot.gross))
            tops.append(high_value)
            bottoms.append(low_value)
            labels.add(next(lab for value, lab in values if value == high_value))
        top = sum(tops, Decimal(0))
        high = (max(shares) * top / 100).quantize(Decimal("0.01"))
        label = f" {next(iter(labels))}" if len(labels) == 1 else ""
        # Lots counted together only when the term says so; else each on its own.
        bottom = sum(bottoms, Decimal(0)) if len(chosen) == 1 or _TOGETHER.search(text) else max(bottoms)
        lenient = not _OPTIONS.search(text) and not _OTHER_BASE.search(text)
        low = (min(shares) * bottom / 100).quantize(Decimal("0.01")) if lenient else None
        # "150% της αξίας του τμήματος, ήτοι τουλάχιστον 240.000 €": a figure
        # the term states may be lower than the share works out; never say
        # "not met" above it.
        on_page, off_page = _stated(term, text, context)
        if low is not None and (on_page | off_page):
            low = min(low, min(on_page | off_page))
        return Limit(high, low, f"{_percent(max(shares))} της αξίας {euros(top)}{label}"), None
    if rule in ("PER_LOT_SUM", "PER_LOT"):
        amounts = _amounts(term)
        missing = [lot for lot in chosen if lot.key not in amounts]
        if missing:
            return None, f"Δεν βρέθηκε στη διακήρυξη το ποσό για: {names(missing)}."
        figures = [amounts[lot.key] for lot in chosen]
        total = sum(figures, Decimal(0))
        added = rule == "PER_LOT_SUM" and bool(_SUMMED.search(text))
        if len(chosen) == 1:
            return Limit(total, total), None
        if added:
            return Limit(total, total, "άθροισμα των τμημάτων"), None
        # Nothing says the amounts add up: the sum to say "met", the largest
        # to say "not met".
        return Limit(total, max(figures), "ανά τμήμα· το άθροισμα, αν προστίθενται"), None
    if rule == "SAME":
        on_page, off_page = _stated(term, text, context)
        if len(on_page) != 1 or off_page:
            return None, NO_SINGLE_AMOUNT
        amount = next(iter(on_page))
        # Named per lot, or the value itself: not a floor for "not met".
        floor = None if _PER_LOT.search(text) or _VALUE_NAMED.search(text) else amount
        return Limit(amount, floor), None
    return None, None


def _own_limit(term: dict[str, Any], text: str, lot: Lot, context: Context) -> tuple[Limit | None, str | None]:
    """What a term about one lot asks for that lot."""
    if _rule(term, text) == "SHARE":
        limit, why = limit_for(term, text, (lot,), context)
        if limit is None:
            return limit, why
        # A threshold the page prints above the share counts to say "met";
        # the lot's own value quoted is not a threshold.
        on_page, _ = _stated(term, text, context)
        values = {value for value in (lot.net, lot.gross) if value is not None}
        thresholds = {amount for amount in on_page if not any(abs(amount - v) <= 1 for v in values)}
        if thresholds and max(thresholds) > limit.high:
            return Limit(max(thresholds), limit.low, "το ποσό της διακήρυξης"), None
        return limit, None
    amount = _amounts(term).get(lot.key)
    if amount is not None:
        return Limit(amount, amount), None
    if _shares(text) != set():
        return None, UNCLEAR  # a share of something else, or unclear
    on_page, off_page = _stated(term, text, context)
    if len(on_page) != 1 or off_page:
        return None, NO_SINGLE_AMOUNT
    amount = next(iter(on_page))
    return Limit(amount, None if _VALUE_NAMED.search(text) else amount), None


def _against(term: dict[str, Any], text: str, limit: Limit, context: Context) -> FactCheck:
    if _topic(term, text) == "TURNOVER":
        return turnover_against(term, text, context, limit)
    return capacity_against(context, _topic(term, text) or "GUARANTEE", limit)


def _check(term: dict[str, Any], text: str, chosen: tuple[Lot, ...], lots: tuple[Lot, ...],
           context: Context) -> FactCheck | None:
    """A term about all the lots (or several) against these lots; None when it does not ask about them."""
    asked = _applies(term, chosen, lots)
    if asked is None:
        return FactCheck(OPEN, "Ο όρος αναφέρει τμήματα που δεν βρέθηκαν στη διακήρυξη· επιβεβαιώστε τα.")
    if not asked:
        return None
    limit, why = limit_for(term, text, asked, context)
    if limit is None:
        return FactCheck(OPEN, why or "")
    return _against(term, text, limit, context)


def _own_check(group: list[dict[str, Any]], texts: dict[int, str], chosen: tuple[Lot, ...],
               lots: tuple[Lot, ...], context: Context) -> FactCheck | None:
    """Terms of one kind each about one lot ("Τμήμα 1: 240.000 €, Τμήμα 2:
    88.000 €"), for the lots chosen: added up to say "met"; to say "not met",
    added up only when they say so, else the largest."""
    highs: dict[str, Decimal] = {}
    lows: dict[str, Decimal] = {}
    used: list[dict[str, Any]] = []
    for term in group:
        lot = _own_lot(term, lots)
        if lot not in chosen:
            continue
        limit, why = _own_limit(term, texts[id(term)], lot, context)
        if limit is None:
            return FactCheck(OPEN, f"{names([lot])}: {why}")
        used.append(term)
        # Two terms for the same lot both apply: the larger binds.
        highs[lot.key] = max(highs.get(lot.key, Decimal(0)), limit.high)
        if limit.low is not None:
            lows[lot.key] = max(lows.get(lot.key, Decimal(0)), limit.low)
    if not used:
        return None
    text = " ".join(texts[id(term)] for term in used)
    if len(highs) == 1:
        lot_key_ = next(iter(highs))
        return _against(used[0], text, Limit(highs[lot_key_], lows.get(lot_key_)), context)
    together = bool(_TOGETHER.search(text))
    # Known lows are a lower bound either way.
    low = (sum(lows.values(), Decimal(0)) if together else max(lows.values())) if lows else None
    basis = "άθροισμα των τμημάτων" if together else "ανά τμήμα· το άθροισμα, αν προστίθενται"
    return _against(used[0], text, Limit(sum(highs.values(), Decimal(0)), low, basis), context)


def _choices(lots: tuple[Lot, ...], max_lots: int | None) -> list[tuple[Lot, ...]]:
    largest = min(max_lots or len(lots), len(lots))
    if len(lots) > MAX_COMBINED:
        return [(lot,) for lot in lots] + ([lots] if largest == len(lots) else [])
    return [combo for size in range(1, largest + 1) for combo in subsets(lots, size)]


def _label(found: FactCheck) -> str:
    return MET if found.status == MET else UNSURE if found.status == OPEN else NOT_MET


def plan(terms: list[dict[str, Any]], context: Context) -> LotPlan | None:
    """Every lot combination against the money terms that follow the lots.
    None when the tender has no lots to choose or no such term."""
    lots = tuple(context.lots)
    money = [term for term in terms if is_lot_term(term, lots)]
    if len(lots) < 2 or not money:
        return None
    texts = {id(term): _text(term) for term in money}
    shared = [term for term in money if _own_lot(term, lots) is None]
    own: dict[str, list[dict[str, Any]]] = {}
    for term in money:
        if _own_lot(term, lots) is not None:
            own.setdefault(_topic(term, texts[id(term)]) or "GUARANTEE", []).append(term)
    results: list[Combination] = []
    by_term: dict[str, dict[tuple[str, ...], FactCheck]] = {}
    for chosen in _choices(lots, context.max_lots):
        keys = tuple(lot.key for lot in chosen)
        checks = []
        for term in shared:
            found = _check(term, texts[id(term)], chosen, lots, context)
            if found is not None:
                checks.append(found)
                by_term.setdefault(term["term"], {})[keys] = found
        for group in own.values():
            found = _own_check(group, texts, chosen, lots, context)
            if found is None:
                continue
            checks.append(found)
            for term in group:
                if _own_lot(term, lots) in chosen:
                    by_term.setdefault(term["term"], {})[keys] = found
        statuses = {_label(found) for found in checks}
        status = NOT_MET if NOT_MET in statuses else UNSURE if UNSURE in statuses else MET
        reasons = tuple(dict.fromkeys(found.reason for found in checks if _label(found) == status and found.reason))
        net = sum((lot.net for lot in chosen), Decimal(0)) if all(lot.net for lot in chosen) else None
        gross = sum((lot.gross for lot in chosen), Decimal(0)) if all(lot.gross for lot in chosen) else None
        results.append(Combination(tuple(lot.id for lot in chosen), status, reasons, net, gross))
    sentence = _sentence(lots, results, context.max_lots)
    term_checks = {term["term"]: _for_the_tender(term, lots, by_term.get(term["term"], {}), results, sentence)
                   for term in money}
    return LotPlan(lots, context.max_lots, tuple(results), sentence, term_checks)


def _for_the_tender(term: dict[str, Any], lots: tuple[Lot, ...], found_by: dict[tuple[str, ...], FactCheck],
                    results: list[Combination], sentence: str) -> FactCheck:
    """A money term for the tender as a whole. Met when the company can bid
    for some lots that meet every such term; not met only when no lot can be
    bid for on its own and this term is one reason; open otherwise. A term
    about one lot the company cannot cover does not concern the lots it can."""
    singles = [combo for combo in results if len(combo.lots) == 1]
    every_lot_fails = bool(singles) and all(combo.status == NOT_MET for combo in singles)
    lot = _own_lot(term, lots)
    own = found_by.get((lot.key,)) if lot is not None else None
    if any(combo.status == MET for combo in results):
        if own is not None and own.status != MET:
            if _label(own) == NOT_MET:
                return FactCheck(NOT_APPLICABLE, f"{names([lot])}: {own.reason} {sentence}".strip(), own.facts)
            return FactCheck(OPEN, f"{names([lot])}: {own.reason} {sentence}".strip(), own.facts, own.action)
        facts = sorted({seq for found in found_by.values() if found.status == MET for seq in found.facts})
        return FactCheck(MET, sentence, tuple(facts))
    failed = [found for keys, found in found_by.items() if len(keys) == 1 and _label(found) == NOT_MET]
    if every_lot_fails and failed:
        first = failed[0]
        return FactCheck(first.status, f"Ούτε για ένα τμήμα μόνο του: {first.reason}", first.facts, first.action)
    return FactCheck(OPEN, sentence)


def _sentence(lots: tuple[Lot, ...], results: list[Combination], max_lots: int | None) -> str:
    met = [combo for combo in results if combo.status == MET]
    by_ids = {combo.lots: combo for combo in results}
    everything = by_ids.get(tuple(lot.id for lot in lots))
    allowed = f" (επιτρέπεται προσφορά έως {max_lots})" if max_lots and max_lots < len(lots) else ""
    if not met:
        if results and all(combo.status == NOT_MET for combo in results):
            return "Δεν καλύπτετε τους οικονομικούς όρους ούτε για ένα τμήμα μόνο του."
        first = next((reason for combo in results if combo.status == UNSURE for reason in combo.reasons), "")
        return _join("Δεν μπορούμε ακόμη να πούμε για ποια τμήματα καλύπτετε τους οικονομικούς όρους.", first)
    if everything is not None and everything.status == MET:
        return f"Καλύπτετε τους οικονομικούς όρους για όλα τα τμήματα μαζί ({len(lots)})."
    sets = [set(combo.lots) for combo in met]
    largest = [combo for combo in met if not any(set(combo.lots) < other for other in sets)]
    shown = largest[:4]
    keyed = {lot.id: lot for lot in lots}
    options = " ή ".join(names([keyed[i] for i in combo.lots]) for combo in shown)
    more = f" (και {len(largest) - len(shown)} ακόμη συνδυασμοί)" if len(largest) > len(shown) else ""
    if everything is not None and everything.status == NOT_MET:
        tail = ", όχι και τα δύο" if len(lots) == 2 else ", όχι όλα μαζί"
    elif everything is None:
        tail = allowed
    else:
        tail = "· για μεγαλύτερους συνδυασμούς ελέγξτε τους όρους"
    return f"Μπορείτε να διεκδικήσετε: {options}{more}{tail}."


def _join(first: str, second: str) -> str:
    return f"{first} {second}".strip() if second else first
