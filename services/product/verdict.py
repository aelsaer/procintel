"""The verdict of a tender: Go, Go with partner, Consider or Skip.

The reader is an SME owner who wants to know, in one sentence, whether this
tender deserves their time and money. The rules below are read top to bottom
and the first one that applies decides. They use facts only: the published
tender, the company's own profile and requirements list, and what happened in
comparable past awards. Nothing here is a prediction of a win.

The odds come from past tenders that looked the same (services/analytics/odds.py)
and describe companies new to the buyer as a group, not the reader's own
chance. When there is too little to compare, the verdict is Consider and the
sentence says what is missing. It never guesses.

`scripts/backtest_bid_signals.py` checks the result against past tenders.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from services.alerts.evaluate import rule_matches
from services.analytics.bid_signals import (
    COMPUTABLE,
    CONTESTED,
    DIRECT_GROUP,
    LOCKED,
    OPEN,
    UNKNOWN,
    BidSignals,
    euros,
    procedure_category,
)
from services.analytics.payment_record import PaymentRecord
from services.analytics.payment_record import describe as describe_payments
from services.analytics.odds import FULL_HISTORY_MONTHS, LOCKED_BELOW, LONG_STREAK, OPEN_FROM, in_words
from services.intelligence.requirement_reader import CONFIRM_CHARS, _clip, to_confirm

from .bid_cost import CostEstimate, MarginEstimate

_ATHENS = ZoneInfo("Europe/Athens")

GO = "GO"
GO_WITH_PARTNER = "GO_WITH_PARTNER"
CONSIDER = "CONSIDER"
SKIP = "SKIP"
WATCH = "WATCH"
CHECK_INVITATION = "CHECK_INVITATION"

# INFO: a known fact that is neither good nor bad news. NEUTRAL: not known yet.
GOOD, WARN, BAD, INFO, NEUTRAL = "GOOD", "WARN", "BAD", "INFO", "UNKNOWN"
HIGH, MEDIUM, LOW = "HIGH", "MEDIUM", "LOW"

# The older three-way value kept for saved bid workspaces and API clients.
RECOMMENDATION = {WATCH: "CONDITIONAL", CHECK_INVITATION: "CONDITIONAL",
                  GO: "BID", GO_WITH_PARTNER: "CONDITIONAL", CONSIDER: "CONDITIONAL", SKIP: "NO_BID"}

# What another company can bring in a joint bid or by lending its capacity
# (Law 4412/2016, art. 78). Exclusion grounds and legal standing it cannot.
PARTNER_CAN_COVER = {"FINANCIAL", "TECHNICAL", "CERTIFICATE"}
PARTNER_CANNOT_COVER = {"ELIGIBILITY", "LEGAL"}

# Skips that rest on measured odds, not on a fact about the tender: the buyer
# keeps this work for companies it knows. Newcomers still won some of them
# (docs/architecture/verdict.md), so an owner with a clear edge may set the
# Skip aside, with a reason that is kept.
CLOSED_RULES = ("CLOSED_TO_NEWCOMERS", "SAME_WINNER", "CURRENT_SUPPLIER")
# Nothing to ask about a tender that is over or not for the company.
_NOTHING_TO_ASK = ("DEADLINE_PASSED", "CANCELLED", "ALREADY_AWARDED", "OUT_OF_FIELD", "TOO_SMALL")


@dataclass(frozen=True)
class Thresholds:
    min_days_to_prepare: int = 5
    slow_payment_days: float = 120.0
    high_cancellation_pct: float = 30.0
    dominant_supplier_pct: float = 50.0
    solid_history_months: int = FULL_HISTORY_MONTHS
    solid_group_size: int = 30


DEFAULT_THRESHOLDS = Thresholds()


@dataclass(frozen=True)
class TenderFacts:
    now: datetime
    deadline: datetime | None = None       # stated by the latest notice
    last_deadline: datetime | None = None  # the latest one any of its notices states
    cancelled: bool = False
    announced: bool | None = None          # False: only the buyer's request for funds so far, no call for bids
    awarded: bool = False
    awarded_to: str | None = None
    awarded_on: date | None = None
    budget: Decimal | None = None
    field_match: bool | None = None     # None: the profile names no CPV or keyword
    region_match: bool | None = None    # None: no region in the profile or the tender
    amount_min: Decimal | None = None
    amount_max: Decimal | None = None
    # requirement_type, title, status, mandatory; UNREVIEWED means nobody looked yet
    requirements: tuple[dict[str, Any], ...] = ()
    # A tender in lots: which lots the company's confirmed facts let it bid
    # for (services/product/lots.py), when there are some.
    lots: str | None = None
    budget_net: Decimal | None = None      # without VAT, from the latest notice or request
    procedure: str | None = None           # as the latest notice states it
    requested_on: date | None = None       # the buyer's first request for funds
    # Measured outcome of requests of this size (services/analytics/direct_award.py),
    # when nothing is announced yet and a direct award is the clear rule.
    direct_award: dict[str, Any] | None = None
    bid_cost: Decimal | None = None        # what preparing one offer costs the company
    margin_pct: Decimal | None = None      # what it keeps from a contract it wins, in %
    # Estimated for this tender when the profile does not state them (bid_cost.py).
    cost_estimate: CostEstimate | None = None
    margin_estimate: MarginEstimate | None = None
    # The tender's items against signed contracts (services/analytics/unit_prices.py).
    unit_prices: dict[str, Any] | None = None
    # The workspace's own company: the records carrying the ΑΦΜ in its profile.
    own_supplier_ids: frozenset[str] = frozenset()
    # Its earlier awards from this buyer: {"awards": count, "last_on": date}.
    known_to_buyer: dict[str, Any] | None = None
    # What the owner confirmed: INVITATION, FRAMEWORK, JOINT -> CONFIRMED,
    # REFUSED or UNKNOWN (the decision desk, the tender page, the list).
    access: dict[str,str] = field(default_factory=dict)
    # The owner's reason for bidding although the market looks closed
    # (CLOSED_RULES); None when no override is in force.
    override: str | None = None
    scope_issues: tuple[str,...] = ()
    # A call-off under a framework agreement, from the title.
    call_off: bool = False
    # The buyer's earlier contract this one repeats (services/analytics/repeat_purchase.py)
    # and what happened to measured repeats: signed_on, supplier_names, yours,
    # new_supplier_pct, same_supplier_pct, cases, scope (CPV division or None).
    repeat: dict[str, Any] | None = None
    # What changed on the tender and around it, one sentence each
    # (services/product/what_changed.py). None: not looked up.
    changes: tuple[str, ...] | None = None
    # Does the buyer pay, do its contracts finish (services/analytics/payment_record.py),
    # and the country's record measured the same way, for comparison.
    payment_record: PaymentRecord | None = None
    country_payments: PaymentRecord | None = None


@dataclass(frozen=True)
class Answer:
    key: str
    question: str
    answer: str
    tone: str


@dataclass(frozen=True)
class Verdict:
    verdict: str
    headline: str
    decided_by: str
    certainty: str
    answers: list[Answer] = field(default_factory=list)
    partner_for: list[str] = field(default_factory=list)
    # A direct award: only the companies the buyer asks can take part, so
    # the owner is asked whether it did, and the answer in effect.
    asks_invitation: bool = False
    invitation: str | None = None
    # The rule the owner may set aside with a reason (CLOSED_RULES).
    overridable: str | None = None

    @property
    def recommendation(self) -> str:
        return RECOMMENDATION[self.verdict]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


# --- company profile versus tender -------------------------------------------


def profile_fit(
    profile: dict[str, Any] | None, *, title: str | None, cpv_codes: Iterable[str],
    nuts_codes: Iterable[str], location_names: Iterable[str],
    main_cpv_codes: Iterable[str] | None = None,
) -> tuple[bool | None, bool | None]:
    """(is it our kind of work, is it our region); None when it cannot be told.

    The same matching the opportunity list uses, asked one question at a time
    so the verdict can name the reason. With `main_cpv_codes`, a tender whose
    codes span many CPV divisions is ours only when one of its main codes is."""
    if not profile:
        return None, None
    context: dict[str, Any] = {
        "title": title, "cpv_codes": list(cpv_codes), "nuts_codes": list(nuts_codes),
        "location_names": list(location_names),
    }
    if main_cpv_codes is not None:
        context["main_cpv_codes"] = list(main_cpv_codes)
    field_match: bool | None = None
    if profile.get("cpv_prefixes") or profile.get("keywords"):
        field_match = rule_matches({
            key: profile.get(key) for key in (
                "cpv_prefixes", "keywords", "excluded_cpv_prefixes", "excluded_keywords", "taxonomy_match_mode",
            )
        }, context)
    region_match: bool | None = None
    region = {"nuts_codes": profile.get("nuts_codes") or [], "municipality": profile.get("municipality")}
    if (region["nuts_codes"] and context["nuts_codes"]) or (region["municipality"] and context["location_names"]):
        region_match = rule_matches(region, context)
    return field_match, region_match


# --- reading the signals -----------------------------------------------------


def _values(signals: BidSignals | None) -> dict[str, dict[str, Any]]:
    if signals is None:
        return {}
    return {signal.code: signal.value for signal in signals.signals if signal.status == COMPUTABLE}


def _explanation(signals: BidSignals | None, code: str) -> str | None:
    if signals is None:
        return None
    return next((s.explanation for s in signals.signals if s.code == code and s.status == COMPUTABLE), None)


def _names(items: list[str], limit: int = 3) -> str:
    shown = ", ".join(items[:limit])
    return f"{shown} και {len(items) - limit} ακόμη" if len(items) > limit else shown


def _sentence(text: str) -> str:
    """A full stop, unless the text already ends with a cut-off "…"."""
    return text if text.endswith("…") else f"{text}."


def _known(history: dict[str, Any]) -> str:
    """ "2 αναθέσεις, η τελευταία στις 30/11/2026" """
    count = int(history.get("awards") or 0)
    text = "1 ανάθεση" if count == 1 else f"{count} αναθέσεις"
    last = history.get("last_on")
    return f"{text}, η τελευταία στις {last:%d/%m/%Y}" if last else text


def _titles(requirements: Iterable[dict[str, Any]]) -> list[str]:
    return [str(requirement.get("title") or "απαίτηση χωρίς τίτλο") for requirement in requirements]


def _gaps(facts: TenderFacts) -> list[dict[str, Any]]:
    return [r for r in facts.requirements if r.get("mandatory") and r.get("status") in {"MISSING", "PARTIAL"}]


def _unread(facts: TenderFacts) -> bool:
    """Nobody has yet confirmed that the company meets what the tender asks."""
    mandatory = [r for r in facts.requirements if r.get("mandatory")]
    return not mandatory or any(r.get("status") not in {"MET", "MISSING", "PARTIAL"} for r in mandatory)


def greek_day(moment: datetime) -> str:
    """The date in Greece. A deadline at midnight is the end of the day before."""
    return (moment.astimezone(_ATHENS) - timedelta(minutes=1)).strftime("%d/%m/%Y")


def as_of_now(verdict: str | None, headline: str | None, deadline: datetime | None, *,
              now: datetime | None = None, thresholds: Thresholds = DEFAULT_THRESHOLDS) -> tuple[str | None, str | None]:
    """A stored verdict as the tender page would give it today. The verdict is stored when
    the tender is scored, but "little time to prepare" depends on the day it is read: a Go
    stored a week ago is Consider once the deadline is under `min_days_to_prepare` away,
    as the tender page says. A passed deadline closes a bid."""
    if verdict not in (GO, GO_WITH_PARTNER):
        return verdict, headline
    if deadline is None:
        return CONSIDER, "Επιβεβαιώστε την προθεσμία υποβολής."
    moment = now or datetime.now(timezone.utc)
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    if deadline <= moment:
        return SKIP, f"Η προθεσμία έληξε στις {greek_day(deadline)}."
    if deadline - moment >= timedelta(days=thresholds.min_days_to_prepare):
        return verdict, headline
    return CONSIDER, f"Λίγος χρόνος για την προσφορά: η προθεσμία λήγει στις {greek_day(deadline)}."


def _history_too_short(signals: BidSignals) -> bool:
    """True when only the short award history keeps the odds unknown."""
    return any(signal.code == "W-03" and "history_months" in signal.value for signal in signals.signals)


# --- what bidding is worth --------------------------------------------------

# Used only when a tender states its amount with VAT alone.
STANDARD_VAT = 0.24


@dataclass(frozen=True)
class Economics:
    """What one offer can bring the company, from its own cost and margin.

    The newcomer share is for all companies new to the buyer together, so
    `best_case` is an upper limit for any one of them, never a forecast."""
    profit: float              # kept from the contract if won, at the usual winning price
    cost: float
    discounted: bool           # the winners' usual discount was applied to the budget
    one_in: int | None         # must win at least 1 in this many to cover the cost; None: never
    newcomer_pct: float | None
    best_case: float | None    # per offer, if it won as often as all newcomers together
    cost_estimate: CostEstimate | None = None      # set when the cost was estimated
    margin_estimate: MarginEstimate | None = None  # set when the margin was estimated

    @property
    def estimated(self) -> bool:
        return self.cost_estimate is not None or self.margin_estimate is not None

    def estimate_note(self) -> str:
        parts = [estimate.describe() for estimate in (self.cost_estimate, self.margin_estimate) if estimate]
        if not parts:
            return ""
        return f" Εκτίμηση για αυτόν τον διαγωνισμό: {'· '.join(parts)}. Διορθώστε τα στο προφίλ σας."


def is_direct_award(facts: TenderFacts) -> bool:
    return (facts.announced is False and facts.direct_award is not None) or (
        procedure_category(facts.procedure) == "DIRECT"
    )


def bid_economics(facts: TenderFacts, signals: BidSignals | None) -> Economics | None:
    cost_estimate = facts.cost_estimate if facts.bid_cost is None else None
    margin_estimate = facts.margin_estimate if facts.margin_pct is None else None
    bid_cost = facts.bid_cost if facts.bid_cost is not None else (cost_estimate.amount if cost_estimate else None)
    margin_pct = facts.margin_pct if facts.margin_pct is not None else (
        margin_estimate.pct if margin_estimate else None)
    if bid_cost is None or margin_pct is None:
        return None
    if facts.budget_net is not None and facts.budget_net > 0:
        price = float(facts.budget_net)
    elif facts.budget is not None and facts.budget > 0:
        price = float(facts.budget) / (1 + STANDARD_VAT)
    else:
        return None
    discount = _values(signals).get("P-01")
    if discount:
        price *= 1 - min(max(float(discount["median"]), 0.0), 90.0) / 100
    profit = price * float(margin_pct) / 100
    cost = float(bid_cost)
    one_in = None if profit <= cost else (int(profit // cost) if cost > 0 else 1)
    newcomer = signals.newcomer_chance_pct if signals is not None else None
    best_case = newcomer / 100 * profit - cost if newcomer is not None else None
    return Economics(profit, cost, bool(discount), one_in, newcomer, best_case, cost_estimate, margin_estimate)


# From this many on, the cost of an offer hardly matters.
EASY_PAYBACK = 50


def _is_it_worth_the_cost(facts: TenderFacts, signals: BidSignals | None) -> Answer:
    question = "Αξίζει το κόστος;"
    economics = bid_economics(facts, signals)
    if is_direct_award(facts):
        # The money first: on the tender page an answer shows its first sentence.
        text = "Σε απευθείας ανάθεση αρκεί συνήθως μια οικονομική προσφορά, οπότε το κόστος της είναι μικρό."
        if economics is not None:
            text = f"Αν την πάρετε, σας μένουν περίπου {euros(economics.profit)}. {text}"
            if economics.margin_estimate is not None:
                text += f" Εκτίμηση: {economics.margin_estimate.describe()}. Διορθώστε το στο προφίλ σας."
        return Answer("worth", question, text, INFO)
    answer = _worth_answer(facts, economics, question)
    if economics is None or not economics.estimated:
        return answer
    return Answer(answer.key, answer.question, answer.answer + economics.estimate_note(), answer.tone)


def _worth_answer(facts: TenderFacts, economics: Economics | None, question: str) -> Answer:
    if economics is None:
        no_cost = facts.bid_cost is None and facts.cost_estimate is None
        if no_cost or (facts.margin_pct is None and facts.margin_estimate is None):
            return Answer("worth", question, "Γράψτε στο προφίλ σας πόσο σας κοστίζει μια προσφορά και τι ποσοστό "
                          "κέρδους σας μένει, για να δείτε αν ο διαγωνισμός βγάζει το κόστος του.", NEUTRAL)
        return Answer("worth", question, "Ο προϋπολογισμός δεν είναι γνωστός.", NEUTRAL)
    usual = " με την τιμή που δίνουν συνήθως οι νικητές" if economics.discounted else ""
    if economics.one_in is None:
        return Answer("worth", question, (
            f"Ακόμη κι αν κερδίσετε{usual}, σας μένουν περίπου {euros(economics.profit)}, λιγότερα από τα "
            f"{euros(economics.cost)} που κοστίζει η προσφορά."
        ), BAD)
    if economics.one_in >= EASY_PAYBACK:
        payback = (
            f"Το κόστος της προσφοράς ({euros(economics.cost)}) βγαίνει ακόμη κι αν κερδίζετε 1 στους "
            f"{EASY_PAYBACK} τέτοιους διαγωνισμούς."
        )
    else:
        payback = (
            f"Για να βγαίνει το κόστος της προσφοράς ({euros(economics.cost)}), πρέπει να κερδίζετε "
            f"τουλάχιστον 1 στους {economics.one_in} τέτοιους διαγωνισμούς."
        )
    text = f"Αν κερδίσετε{usual}, σας μένουν περίπου {euros(economics.profit)}. {payback}"
    if economics.best_case is None or economics.newcomer_pct is None:
        return Answer("worth", question, text, NEUTRAL)
    together = f"Οι εταιρείες νέες για τον φορέα κερδίζουν όλες μαζί {in_words(economics.newcomer_pct)}"
    if economics.best_case < 0:
        return Answer("worth", question, f"{text} {together}, άρα δεν βγαίνει ούτε στην καλύτερη περίπτωση.", BAD)
    if economics.best_case < economics.cost:
        return Answer("worth", question, f"{text} {together}: βγαίνει οριακά, μόνο αν είστε από τους ισχυρότερους.", WARN)
    return Answer("worth", question, f"{text} {together}: αν είστε από τους ισχυρότερους, αξίζει.", GOOD)


# --- the five questions the brief answers ------------------------------------


def reserved_terms(facts: TenderFacts) -> list[dict[str, Any]]:
    """Terms the reading found reserved to one named company or product, that
    the company is not known to meet (it would be MET if it held them)."""
    return [
        item for item in facts.requirements
        if item.get("reserved_to") and item.get("status") != "MET" and item.get("mandatory", True)
    ]


def _reserved_sentence(items: list[dict[str, Any]]) -> str:
    first = items[0]
    term = _clip(str(first.get("source_excerpt") or first.get("title") or ""), CONFIRM_CHARS)
    return f"ένας όρος ταιριάζει μόνο σε «{first['reserved_to']}»: «{term}»"


def _can_i_bid(facts: TenderFacts) -> Answer:
    question = "Μπορώ να συμμετάσχω;"
    notes: list[str] = []
    tone = GOOD
    if reserved := reserved_terms(facts):
        notes.append(_sentence(f"Μάλλον όχι: {_reserved_sentence(reserved)}. Ελέγξτε τον όρο στη διακήρυξη"))
        tone = BAD
    if facts.field_match is False:
        notes.append("Δεν ταιριάζει με τους κωδικούς CPV και τις λέξεις του προφίλ σας.")
        tone = BAD
    elif facts.field_match:
        notes.append("Είναι στο αντικείμενό σας.")
    if facts.region_match is False:
        notes.append("Είναι εκτός των περιοχών του προφίλ σας.")
        tone = BAD if tone == BAD else WARN
    if facts.lots:
        notes.append(facts.lots)
    gaps = _gaps(facts)
    if gaps:
        notes.append(f"Δεν καλύπτετε: {_names(_titles(gaps))}.")
        tone = BAD
    elif confirm := to_confirm(list(facts.requirements)):
        notes.append(_sentence(f"Διαβάσαμε τους όρους της διακήρυξης. Επιβεβαιώστε ότι έχετε: {_names(confirm)}"))
        tone = BAD if tone == BAD else WARN
    elif _unread(facts):
        notes.append("Οι απαιτήσεις της διακήρυξης δεν έχουν ελεγχθεί ακόμη.")
        tone = BAD if tone == BAD else (WARN if tone == WARN else NEUTRAL)
    else:
        notes.append("Καλύπτετε όλες τις υποχρεωτικές απαιτήσεις που έχουν καταγραφεί.")
    return Answer("can_bid", question, " ".join(notes), tone)


def _can_i_win(facts: TenderFacts, signals: BidSignals | None) -> Answer:
    question = "Μπορώ να κερδίσω;"
    known = (
        f"Ο φορέας σας γνωρίζει: σας έχει δώσει {_known(facts.known_to_buyer)}."
        if facts.known_to_buyer else None
    )
    if signals is None:
        text = "Δεν υπάρχουν στοιχεία για συγκρίσιμες αναθέσεις."
        return Answer("can_win", question, f"{text} {known}" if known else text, GOOD if known else NEUTRAL)
    tone = {OPEN: GOOD, CONTESTED: WARN, LOCKED: BAD}.get(signals.winnability, NEUTRAL)
    reasons = list(signals.winnability_reasons)
    if known:
        reasons.append(known)
        tone = WARN if tone == BAD else tone
    return Answer("can_win", question, " ".join(reasons), tone)


def _versus(difference_pct: float) -> str:
    if abs(difference_pct) < 0.5:
        return "στην ίδια τιμή με"
    return f"{abs(difference_pct):.0f}% {'κάτω από' if difference_pct < 0 else 'πάνω από'}"


def unit_price_text(unit_prices: dict[str, Any] | None) -> str:
    """What signed contracts paid for the tender's own items."""
    if not unit_prices:
        return ""
    parts = []
    if unit_prices.get("compared"):
        parts.append(
            f"Για {unit_prices['compared']} από τα {unit_prices['items']} είδη, άλλοι φορείς πλήρωσαν σε συμβάσεις "
            f"στο διάμεσο {_versus(unit_prices['median_difference_pct'])} την τιμή του προϋπολογισμού εδώ."
        )
    if unit_prices.get("bought_before"):
        parts.append(
            f"Ο ίδιος φορέας είχε αγοράσει {unit_prices['bought_before']} από τα είδη με σύμβαση· η τελευταία τιμή "
            f"του ήταν στο διάμεσο {_versus(unit_prices['bought_before_difference_pct'])} την τιμή εδώ."
        )
    return " ".join(parts)


def _at_what_price(facts: TenderFacts, signals: BidSignals | None) -> Answer:
    question = "Σε τι τιμή;"
    price = _values(signals).get("P-01")
    items = unit_price_text(facts.unit_prices)
    if not price:
        if items:
            return Answer("price", question, items, INFO)
        return Answer("price", question, "Δεν υπάρχουν αρκετές τιμές νικητών για σύγκριση.", NEUTRAL)
    low, high = max(0.0, price["p25"]), max(0.0, price["p75"])
    sample = next(s.sample for s in signals.signals if s.code == "P-01")
    if high < 1:
        text = f"Οι νικητές έδωσαν σχεδόν όλο τον προϋπολογισμό ({sample} διαγωνισμοί)."
    else:
        text = (
            f"Οι νικητές έδωσαν συνήθως {low:.0f}–{high:.0f}% κάτω από τον προϋπολογισμό "
            f"({sample} διαγωνισμοί)."
        )
        if facts.budget and facts.budget > 0:
            budget = float(facts.budget)
            text += f" Εδώ αυτό σημαίνει {euros(budget * (1 - high / 100))} έως {euros(budget * (1 - low / 100))}."
    if price.get("at_budget"):
        text += (f" Δεν μετρήθηκαν άλλοι {price['at_budget']}, όπου η κατακύρωση γράφει ακριβώς τον προϋπολογισμό "
                 "(συχνά αντιγραμμένο αντί για την τιμή του νικητή).")
    if items:
        text += f" {items}"
    return Answer("price", question, text, INFO)


def _payments_known(record: PaymentRecord | None) -> bool:
    return record is not None and any(
        figure is not None and not figure.wide for figure in (record.paid_in_time, record.paid_in_full))


def _is_the_buyer_worth_it(signals: BidSignals | None, limits: Thresholds, facts: TenderFacts | None = None) -> Answer:
    question = "Αξίζει ο φορέας;"
    values = _values(signals)
    notes: list[str] = []
    tone = GOOD
    payment, cancelled, concentration = values.get("B-03"), values.get("B-05"), values.get("B-01")
    record = facts.payment_record if facts is not None else None
    if record is not None:
        # Measured with the uncertainty stated; replaces the median delay,
        # which ignored unpaid contracts.
        payment = None
        record_notes, record_tone = describe_payments(record, facts.country_payments)
        notes.extend(record_notes)
        if record_tone == WARN:
            tone = WARN
    if payment:
        notes.append(f"Πληρώνει συνήθως σε {payment['buyer_median_days']:.0f} ημέρες από τη σύμβαση.")
        if payment["buyer_median_days"] > limits.slow_payment_days:
            tone = WARN
    if cancelled:
        notes.append(f"Ακυρώνει το {cancelled['rate_pct']:.0f}% των διαγωνισμών του.")
        if cancelled["rate_pct"] >= limits.high_cancellation_pct:
            tone = WARN
    if concentration:
        share = concentration.get("value_top_share_pct") or 0.0
        supplier = concentration.get("value_top_supplier_name")
        if not supplier or share < concentration["top_share_pct"]:
            share, supplier = concentration["top_share_pct"], concentration["top_supplier_name"]
            notes.append(f"Ο μεγαλύτερος ανάδοχός του, {supplier}, πήρε το {share:.0f}% των αναθέσεων.")
        else:
            notes.append(f"Ο μεγαλύτερος ανάδοχός του, {supplier}, πήρε το {share:.0f}% των χρημάτων.")
        if share >= limits.dominant_supplier_pct:
            tone = WARN
    if not notes:
        return Answer("buyer", question, "Δεν υπάρχουν αρκετά στοιχεία για πληρωμές, ακυρώσεις ή αναδόχους.", NEUTRAL)
    if not payment and not _payments_known(record):
        if record is None or (record.paid_in_time is None and record.paid_in_full is None):
            notes.append("Δεν ξέρουμε ακόμη πόσο γρήγορα πληρώνει.")
        tone = WARN if tone == WARN else NEUTRAL
    return Answer("buyer", question, " ".join(notes), tone)


def _who_will_i_face(signals: BidSignals | None, own: frozenset[str] = frozenset()) -> Answer:
    question = "Ποιους θα αντιμετωπίσω;"
    values = _values(signals)
    everyone = (values.get("W-06") or {}).get("competitors") or []
    rivals = [rival for rival in everyone if str(rival.get("supplier_id")) not in own]
    you = next((rival for rival in everyone if str(rival.get("supplier_id")) in own), None)
    yours = f" Εσείς έχετε {you['wins']} {'νίκη' if you['wins'] == 1 else 'νίκες'} σε παρόμοιους." if you else ""
    if not rivals:
        text = "Δεν υπάρχουν αρκετές συγκρίσιμες αναθέσεις για να φανεί ποιοι κερδίζουν."
        return Answer("rivals", question, text + yours, NEUTRAL)
    repeat = [rival for rival in rivals if rival["wins"] >= 2]
    listed = [
        f"{rival['supplier_name']} ({rival['wins']} νίκες"
        + (", έχει κερδίσει και εδώ)" if rival.get("won_at_buyer") else ")")
        for rival in repeat[:3]
    ]
    if listed:
        text = f"Κερδίζουν συχνότερα παρόμοιους διαγωνισμούς: {', '.join(listed)}."
    else:
        winners = ", ".join(str(rival["supplier_name"]) for rival in rivals[:3])
        text = f"Κανείς δεν έχει κερδίσει παρόμοιο διαγωνισμό πάνω από μία φορά. Πρόσφατοι νικητές: {winners}."
    bids = values.get("W-04")
    if bids:
        count = bids["median"]
        text += f" Συνήθως {'κατατίθεται 1 προσφορά' if round(count) == 1 else f'κατατίθενται {count:.0f} προσφορές'}."
    return Answer("rivals", question, text + yours, INFO)


# --- the decision ------------------------------------------------------------


def _signing_window_closed(facts: TenderFacts) -> bool:
    """A request whose usual signing window has passed may already be given."""
    numbers = facts.direct_award or {}
    if _invited(facts):
        return False
    if facts.announced is not False or facts.requested_on is None or numbers.get("days_p75") is None:
        return False
    return facts.requested_on + timedelta(days=int(numbers["days_p75"])) < facts.now.astimezone(_ATHENS).date()


def _invited(facts: TenderFacts) -> bool:
    return facts.access.get("INVITATION") == "CONFIRMED"


def _overridden(facts: TenderFacts, skipped: str, verdict: Any) -> Verdict:
    """The owner bids although the odds say Skip: the readiness checks still
    apply, and the sentence keeps what was measured."""
    ask = (" Ζητήστε από τον φορέα πρόσκληση για προσφορά." if is_direct_award(facts) and not _invited(facts)
           else "")
    reason = _clip(str(facts.override), 160).rstrip(".")
    return verdict(GO, f"Προχωράτε με δική σας απόφαση («{reason}»), αν και η μέτρηση λέει όχι: {skipped}{ask}",
                   "OWNER_OVERRIDE", LOW)


def _repeat_or_call_off(facts: TenderFacts, verdict: Any) -> Verdict | None:
    """A direct award that goes to whoever already supplies it, or None."""
    if facts.call_off and facts.access.get("FRAMEWORK")!="CONFIRMED":
        return verdict(
            SKIP, "Είναι εκτελεστική σύμβαση συμφωνίας-πλαισίου: την παίρνουν μόνο όσοι έχουν υπογράψει "
            "τη συμφωνία.", "FRAMEWORK_CALL_OFF", HIGH,
        )
    repeat = facts.repeat
    if not repeat or _signing_window_closed(facts):
        return None
    earlier = f"στις {repeat['signed_on']:%d/%m/%Y}"
    if repeat.get("yours"):
        return verdict(
            GO, f"Ο φορέας αγόρασε το ίδιο από εσάς {earlier}: είναι συνέχεια δικής σας δουλειάς. "
            "Βεβαιωθείτε ότι θα σας ζητήσει προσφορά.", "YOUR_REPEAT", MEDIUM,
        )
    new = repeat.get("new_supplier_pct")
    if new is None or new >= OPEN_FROM:
        return None
    who = _names([str(name) for name in repeat.get("supplier_names") or ()] or ["άλλον προμηθευτή"], 2)
    field = f" (CPV {repeat['scope']})" if repeat.get("scope") else ""
    headline = (
        f"Μάλλον θα το ξαναπάρει ο τωρινός προμηθευτής: ο φορέας αγόρασε το ίδιο από {who} {earlier}. "
        f"Όταν ένας φορέας ξαναγοράζει κάτι{field}, εταιρείες νέες για αυτόν, όλες μαζί, το παίρνουν "
        + ("σχεδόν ποτέ." if new < 1 else f"{in_words(new, feminine=True)} φορές.")
    )
    if new < LOCKED_BELOW and facts.override:
        return _overridden(facts, headline, verdict)
    return verdict(SKIP if new < LOCKED_BELOW else CONSIDER, headline, "CURRENT_SUPPLIER", MEDIUM)


def _likely_direct_award(facts: TenderFacts, chance: str | None, value: str, certainty: str, verdict: Any) -> Verdict:
    """A request for funds that will most likely be given without a tender.

    Most such awards follow a published invitation a few days after the
    request; some follow none. Either way the company should ask the buyer to
    send it the invitation, before the contract is signed."""
    numbers = facts.direct_award or {}
    odds = f": {chance}" if chance else ""
    if _invited(facts):
        return verdict(value, f"Ο φορέας σας ζήτησε προσφορά για απευθείας ανάθεση{odds}.", "INVITED", certainty)
    share = numbers.get("direct_pct")
    usual = (
        f"περίπου {round(share / 10):.0f} στα 10 τέτοια αιτήματα που φτάνουν σε σύμβαση δίνονται έτσι"
        if share else "τέτοια αιτήματα δίνονται συνήθως έτσι"
    )
    when = ""
    if facts.requested_on is not None and numbers.get("days_p75") is not None:
        until = facts.requested_on + timedelta(days=int(numbers["days_p75"]))
        if _signing_window_closed(facts):
            return verdict(
                CONSIDER, f"Το αίτημα είναι από {facts.requested_on:%d/%m/%Y}· τέτοια αιτήματα υπογράφονται συνήθως "
                f"μέσα σε {numbers['days_p75']} ημέρες, άρα μπορεί να έχει ήδη δοθεί. Ρωτήστε τον φορέα.",
                "LIKELY_DIRECT_AWARD", LOW,
            )
        when = f", συνήθως έως {until:%d/%m/%Y}"
    odds = f"· {chance}" if chance else ""
    return verdict(
        value, f"Μάλλον θα δοθεί με απευθείας ανάθεση{when}: {usual}. Ζητήστε από τον φορέα να σας στείλει "
        f"την πρόσκληση για προσφορές{odds}.",
        "LIKELY_DIRECT_AWARD", certainty,
    )


NO_CHANGES = ("Δεν έχει αλλάξει κάτι από τη δημοσίευση και δεν βρήκαμε παρόμοια αγορά του φορέα "
              "τα τελευταία 3 χρόνια.")
MAX_CHANGES_SHOWN = 3


def _what_changed(facts: TenderFacts) -> Answer:
    """What happened, in the source's terms; never why."""
    question = "Τι άλλαξε;"
    if not facts.changes:
        return Answer("changed", question, NO_CHANGES, NEUTRAL)
    shown = " ".join(facts.changes[:MAX_CHANGES_SHOWN])
    more = len(facts.changes) - MAX_CHANGES_SHOWN
    if more > 0:
        shown += f" Και {more} ακόμη στην ενότητα «Τι άλλαξε»."
    return Answer("changed", question, shown, INFO)


def decide(
    facts: TenderFacts, signals: BidSignals | None, limits: Thresholds = DEFAULT_THRESHOLDS,
) -> Verdict:
    answers = [
        _can_i_bid(facts),
        _can_i_win(facts, signals),
        _at_what_price(facts, signals),
        _is_the_buyer_worth_it(signals, limits, facts),
        _who_will_i_face(signals, facts.own_supplier_ids),
        _is_it_worth_the_cost(facts, signals),
    ]
    if facts.changes is not None:
        answers.append(_what_changed(facts))
    direct = is_direct_award(facts)
    unread = _unread(facts)
    winnability = signals.winnability if signals is not None else UNKNOWN
    solid = (
        signals is not None and signals.history_months >= limits.solid_history_months
        and signals.group_size >= limits.solid_group_size
    )

    asks = direct and not facts.call_off

    def verdict(value: str, headline: str, rule: str, certainty: str, partner_for: list[str] | None = None) -> Verdict:
        # No positive shortcut (including an incumbent or a repeat) can
        # bypass readiness. Keep the original market assessment in answers.
        if value != SKIP and facts.announced is False and not (asks and _invited(facts)):
            value = CHECK_INVITATION if direct else WATCH
        elif value in (GO, GO_WITH_PARTNER):
            if facts.deadline is None:
                return verdict(CONSIDER, "Επιβεβαιώστε την προθεσμία υποβολής.", "NO_DEADLINE", LOW)
            if facts.deadline - facts.now < timedelta(days=limits.min_days_to_prepare):
                return verdict(CONSIDER, f"Λίγος χρόνος για την προσφορά: η προθεσμία λήγει στις "
                               f"{greek_day(facts.deadline)}.", "LITTLE_TIME", certainty)
            if facts.field_match is None:
                return verdict(CONSIDER, "Συμπληρώστε κωδικούς CPV στο προφίλ.", "NO_PROFILE", LOW)
            if unread:
                terms = to_confirm(list(facts.requirements))
                note = f" Επιβεβαιώστε ότι έχετε: {_names(terms, 2)}." if terms else ""
                return verdict(CONSIDER, "Πρώτα ελέγξτε τις απαιτήσεις της διακήρυξης." + note,
                               "REVIEW_REQUIREMENTS", LOW)
            if any(gap.get("requirement_type") not in PARTNER_CAN_COVER for gap in gaps):
                return verdict(CONSIDER, f"Σας λείπει: {_names(_titles(gaps), 2)}.", "OPEN_GAP", certainty)
            needs = _titles(gaps)
            if facts.amount_max and facts.budget is not None and facts.budget > facts.amount_max:
                needs.append("μέγεθος σύμβασης")
            if facts.region_match is False:
                needs.append("τοπική παρουσία")
            if needs and facts.access.get("JOINT")=="REFUSED":
                return verdict(SKIP,"Δεν επιτρέπεται η κάλυψη από συνεργάτη.","JOINT_REFUSED",HIGH)
            if needs:
                rule = "PARTNER_FOR_GAP" if gaps else (
                    "OUT_OF_REGION" if needs == ["τοπική παρουσία"] else "TOO_LARGE_ALONE"
                )
                value, partner_for = GO_WITH_PARTNER, needs
                headline = f"Ελέγξτε αν επιτρέπεται συνεργάτης για: {_names(needs)}."
        asked = asks and rule not in _NOTHING_TO_ASK
        return Verdict(
            value, headline, rule, certainty, answers, partner_for or [],
            asks_invitation=asked, invitation=facts.access.get("INVITATION") if asked else None,
            overridable=rule if value == SKIP and rule in CLOSED_RULES else None,
        )

    # 1. Nothing left to bid for.
    expired = facts.deadline is not None and facts.deadline <= facts.now
    still_open = facts.last_deadline is not None and facts.last_deadline > facts.now
    if expired and not still_open:
        return verdict(SKIP, f"Η προθεσμία έληξε στις {greek_day(facts.deadline)}.", "DEADLINE_PASSED", HIGH)
    if facts.cancelled:
        return verdict(SKIP, "Ο διαγωνισμός έχει ακυρωθεί.", "CANCELLED", HIGH)
    if facts.awarded:
        winner = f" στην εταιρεία {facts.awarded_to}" if facts.awarded_to else ""
        when = f" στις {facts.awarded_on:%d/%m/%Y}" if facts.awarded_on else ""
        return verdict(SKIP, f"Έχει ήδη ανατεθεί{winner}{when}.", "ALREADY_AWARDED", HIGH)

    # 2. Not for this company.
    if facts.field_match is False:
        return verdict(SKIP, "Δεν είναι στο αντικείμενό σας, σύμφωνα με το προφίλ σας.", "OUT_OF_FIELD", HIGH)
    if facts.amount_min and facts.budget is not None and facts.budget < facts.amount_min:
        return verdict(
            SKIP, f"Είναι μικρότερος ({euros(facts.budget)}) από το ελάχιστο ποσό που έχετε ορίσει "
            f"({euros(facts.amount_min)}).", "TOO_SMALL", HIGH,
        )
    gaps = _gaps(facts)
    closed = [gap for gap in gaps if gap.get("requirement_type") in PARTNER_CANNOT_COVER and gap["status"] == "MISSING"]
    if closed:
        return verdict(
            SKIP, f"Δεν πληροίτε υποχρεωτικό όρο που δεν καλύπτεται από συνεργάτη: {_names(_titles(closed), 2)}.",
            "NOT_ELIGIBLE", HIGH,
        )

    if reserved := reserved_terms(facts):
        return verdict(
            SKIP, _sentence(f"Μάλλον όχι: {_reserved_sentence(reserved)}, εκτός αν είστε εσείς ή συνεργάτης τους"),
            "RESERVED_TO_ONE", MEDIUM,
        )

    economics = None if direct else bid_economics(facts, signals)
    if economics is not None and economics.one_in is None:
        cost = "που εκτιμάμε ότι κοστίζει" if economics.cost_estimate else "που κοστίζει"
        return verdict(
            SKIP, f"Δεν βγαίνει το κόστος: αν κερδίσετε σας μένουν περίπου {euros(economics.profit)}, λιγότερα "
            f"από τα {euros(economics.cost)} {cost} η προσφορά.", "COSTS_MORE_THAN_IT_EARNS",
            LOW if economics.estimated else (MEDIUM if economics.discounted else HIGH),
        )

    if expired:
        return verdict(
            CONSIDER, f"Οι δημοσιεύσεις δεν συμφωνούν: η τελευταία λέει ότι η προθεσμία έληξε στις "
            f"{greek_day(facts.deadline)}, άλλη ισχύει έως {greek_day(facts.last_deadline)}. Ρωτήστε τον φορέα.",
            "DEADLINE_UNCLEAR", LOW,
        )

    values = _values(signals)
    incumbent = values.get("W-01") or {}
    streak = int(incumbent.get("streak") or 0)
    yours = bool(incumbent) and str(incumbent.get("supplier_id")) in facts.own_supplier_ids
    same_again = (
        f"Τις τελευταίες {streak} φορές ο φορέας ανέθεσε κάτι παρόμοιο στον ίδιο, {incumbent['supplier_name']}"
        if streak >= LONG_STREAK and not yours else None
    )

    # 3. A direct award that goes to whoever already supplies it.
    if facts.scope_issues:
        return verdict(CONSIDER," ".join(facts.scope_issues),"LOT_UNRESOLVED",LOW)
    # Only the companies the buyer asks can offer for a direct award.
    if asks and facts.access.get("INVITATION") == "REFUSED":
        return verdict(SKIP, "Σημειώσατε ότι ο φορέας δεν σας ζήτησε προσφορά.", "NOT_INVITED", HIGH)
    if facts.announced is not False and asks and not _invited(facts):
        return verdict(CHECK_INVITATION,"Επιβεβαιώστε την πρόσκληση για το δικό σας ΑΦΜ.","VERIFY_INVITATION",LOW)
    if direct or facts.call_off or facts.announced is False:
        settled = _repeat_or_call_off(facts, verdict)
        if settled is not None:
            return settled

    # 4. The company already does this work for this buyer: the odds of
    # companies new to the buyer are not its odds.
    if yours and not _signing_window_closed(facts):
        times = "την τελευταία φορά" if streak <= 1 else f"τις τελευταίες {streak} φορές"
        return verdict(
            GO, f"Είστε ο τωρινός ανάδοχος: {times} ο φορέας ανέθεσε κάτι παρόμοιο σε εσάς. "
            "Μην το αφήσετε να περάσει.", "YOUR_BUYER", MEDIUM,
        )

    # 5. Too little to compare with, so nothing can be said about the odds.
    if winnability == UNKNOWN or signals is None or signals.newcomer_chance_pct is None:
        if facts.announced is False and facts.direct_award is not None:
            return _likely_direct_award(facts, None, CONSIDER, LOW, verdict)
        months = signals.history_months if signals is not None else 0
        if signals is None or not signals.group_size:
            why = "δεν υπάρχουν παρόμοιες αναθέσεις για σύγκριση"
        elif _history_too_short(signals) and not months:
            why = "δεν έχει φορτωθεί το ιστορικό αναθέσεων πριν από αυτόν τον διαγωνισμό"
        elif _history_too_short(signals):
            why = f"υπάρχει ιστορικό αναθέσεων μόνο για {months} {'μήνα' if months == 1 else 'μήνες'}"
        elif "W-03" in values:
            why = f"η εκτίμηση δεν έχει δοκιμαστεί ακόμη με ιστορικό {months} μηνών"
        elif signals.group_size == 1:
            why = "υπάρχει μόνο 1 παρόμοια ανάθεση για σύγκριση"
        else:
            why = f"υπάρχουν μόνο {signals.group_size} παρόμοιες αναθέσεις για σύγκριση"
        return verdict(CONSIDER, f"Δεν μπορούμε ακόμη να κρίνουμε τις πιθανότητές σας: {why}.", "NO_HISTORY", LOW)

    # 6. Newcomers practically never win here: do not spend money on it,
    # unless the buyer already knows the company.
    chance = (f"σε παρόμοιους διαγωνισμούς, εταιρείες νέες για τον φορέα, όλες μαζί, κέρδισαν "
              f"{in_words(signals.newcomer_chance_pct)}")
    if winnability == LOCKED:
        if facts.known_to_buyer and not same_again:
            return verdict(
                CONSIDER, f"Ο φορέας επιλέγει σχεδόν πάντα εταιρείες που ήδη ξέρει, και εσάς σας ξέρει: "
                f"{_known(facts.known_to_buyer)}. Αξίζει αν το αντικείμενο μοιάζει με όσα του έχετε κάνει.",
                "KNOWN_TO_BUYER", MEDIUM,
            )
        # Nobody holds this work: the buyer has not awarded anything like it in
        # the period. Newcomers won about half of such tenders when measured, so
        # the odds alone never say Skip here.
        if signals.first_purchase:
            return verdict(
                CONSIDER, "Ο φορέας δεν έχει αναθέσει ξανά τέτοιο αντικείμενο στο διάστημα που εξετάσαμε, άρα "
                f"δεν υπάρχει τωρινός ανάδοχος, αν και {chance}. Αξίζει αν το αντικείμενο σας ταιριάζει.",
                "FIRST_PURCHASE", LOW,
            )
        why = same_again or "Ο φορέας επιλέγει σχεδόν πάντα εταιρείες που ήδη ξέρει"
        if facts.override:
            return _overridden(facts, f"{why}: {chance}.", verdict)
        return verdict(
            SKIP, f"{why}: {chance}.", "SAME_WINNER" if same_again else "CLOSED_TO_NEWCOMERS", HIGH if solid else MEDIUM,
        )

    # 7. The odds are not hopeless. What stands in the way?
    certainty = LOW if signals.history_months < limits.solid_history_months else (
        MEDIUM if unread or not solid else HIGH
    )
    if economics is not None and economics.best_case is not None and economics.best_case < 0:
        if economics.estimated and certainty == HIGH:
            certainty = MEDIUM  # the cost or the margin is an estimate
        return verdict(
            SKIP, f"Δεν αξίζει το κόστος: για να βγαίνει, πρέπει να κερδίζετε τουλάχιστον "
            f"1 στους {economics.one_in or 1} τέτοιους διαγωνισμούς, ενώ οι εταιρείες νέες για τον φορέα, "
            f"όλες μαζί, κερδίζουν {in_words(signals.newcomer_chance_pct)}.", "NOT_WORTH_COST", certainty,
        )
    if facts.announced is False and facts.direct_award is not None:
        if signals.group_procedures == DIRECT_GROUP:
            direct_chance = (
                "σε παρόμοιες απευθείας αναθέσεις, εταιρείες νέες για τον φορέα, όλες μαζί, πήραν "
                f"{in_words(signals.newcomer_chance_pct, feminine=True)}"
            )
        else:
            direct_chance = chance
        go = winnability == OPEN and facts.region_match is not False
        return _likely_direct_award(facts, direct_chance, GO if go else CONSIDER, certainty, verdict)
    if facts.announced is False:
        return verdict(
            CONSIDER, f"Δεν έχει προκηρυχθεί ακόμη: είναι αίτημα του φορέα για τη δαπάνη. Παρακολουθήστε το για "
            f"την προκήρυξη· {chance}.", "NOT_ANNOUNCED", certainty,
        )
    if winnability == CONTESTED:
        why = f" {same_again}." if same_again else ""
        return verdict(
            CONSIDER, f"Δύσκολος διαγωνισμός: {chance}.{why} Αξίζει μόνο αν έχετε σαφές πλεονέκτημα.",
            "WEAK_ODDS", certainty,
        )
    return verdict(GO, f"Αξίζει να το δείτε σοβαρά: {chance}.", "GOOD_ODDS", certainty)
