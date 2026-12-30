"""Bid-decision signals for one tender (backlog W-01..W-04, B-01, B-03, P-01, T-01).

Every signal is computed "as of" the tender's publication date, from
`process_rollups` rows awarded before that date, so a historical brief never
uses later information and backtests stay honest. Each signal states its
comparison group, period and sample size; a sample below the minimum returns
`INSUFFICIENT_DATA` instead of a number.

The comparison group widens step by step until it holds enough awarded
processes: same 4-digit CPV and NUTS-2 region, then the same CPV nationwide,
then the same CPV division (2 digits) in the region. A tender is compared with
tenders and a direct-award invitation with direct awards, because most awards
are direct and nobody competes for those; only when no step holds enough of
the same kind do all procedures count, and the group says so.

These are statements of fact about past awards. They carry no judgement about
why a market is concentrated and never attribute motives.
"""

from __future__ import annotations

import re
import statistics
import unicodedata
import uuid
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from . import calibrations
from .odds import FULL_HISTORY_MONTHS, LOCKED_BELOW, LONG_STREAK, OPEN_FROM, Odds, estimate, in_words, usable_months
from .web_presence import load_web_presence

COMPUTABLE = "COMPUTABLE"
INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
DEFAULT_YEARS = 3
DEFAULT_MIN_SAMPLE = 5
# With only a few months loaded, old suppliers still look new, so a raw newcomer
# rate says too much. Rates are shown from three months on, always with their
# period; the verdict uses them only through the tested calibration in odds.py.
DEFAULT_MIN_HISTORY_MONTHS = 3
COVERED_MONTH_SHARE = 0.25

OPEN = "OPEN"
CONTESTED = "CONTESTED"
LOCKED = "LOCKED"
UNKNOWN = "UNKNOWN"

# Which awards the comparison group holds.
COMPETITIVE_GROUP, DIRECT_GROUP, MIXED_GROUP = "COMPETITIVE", "DIRECT", "ALL"
GROUP_PROCEDURE_LABELS = {
    COMPETITIVE_GROUP: "διαγωνισμοί",
    DIRECT_GROUP: "απευθείας αναθέσεις",
    MIXED_GROUP: "όλες οι διαδικασίες",
}


@dataclass(frozen=True)
class Signal:
    code: str
    status: str
    explanation: str
    sample: int
    value: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AwardedProcess:
    process_id: uuid.UUID
    buyer_entity_id: uuid.UUID | None
    awarded_on: date
    supplier_ids: tuple[uuid.UUID, ...]
    max_bids: int | None = None
    discount: Decimal | None = None
    # The award states exactly the budget, often the budget copied into the
    # award, so it is not counted as a price (price_discount).
    at_budget: bool = False
    window_days: int | None = None
    payment_delay_days: int | None = None
    procedure_type: str | None = None
    value_net: Decimal | None = None  # valued awards (or contracts) of the process
    # (supplier, value) for each award naming a single winner; the rest of
    # value_net is unallocated. Empty means "use the single-supplier rule".
    allocations: tuple[tuple[uuid.UUID, Decimal], ...] = ()


@dataclass(frozen=True)
class ValueShares:
    total: Decimal
    allocated: Decimal
    unallocated: Decimal
    top_supplier: uuid.UUID | None
    top_value: Decimal

    @property
    def top_share_pct(self) -> float:
        return percent(float(self.top_value), float(self.total))

    @property
    def unallocated_pct(self) -> float:
        return percent(float(self.unallocated), float(self.total))


@dataclass(frozen=True)
class CompanyRegion:
    """Facts behind one competitor's regional-strength rating."""

    supplier_id: uuid.UUID
    declared_nuts: str | None = None   # most frequent NUTS-3 its awards declare
    gemi_place: str | None = None      # registered municipality/region from ΓΕΜΗ
    registered_nuts: str | None = None # NUTS-3 of the ΓΕΜΗ postcode
    website: str | None = None
    awards: int = 0                    # its awards in the period
    awards_in_region: int = 0          # of which in the tender's NUTS-2 region
    # From the web (services/analytics/web_presence.py); verified own sites only.
    office_nuts: tuple[str, ...] = ()  # NUTS-3 of offices listed on its own website
    certifications: tuple[str, ...] = ()
    website_verified: bool = False
    media_mentions: int = 0            # news mentions before the tender date
    media_in_region: int = 0           # of which by a regional publisher of the tender's NUTS-2
    media_disputes: int = 0


@dataclass(frozen=True)
class TenderRecord:
    """A buyer's published tender, awarded or not (for B-05 and B-06)."""

    process_id: uuid.UUID
    procedure_type: str | None
    window_days: int | None
    cancellation_known: bool
    cancelled: bool


@dataclass(frozen=True)
class BidSignals:
    process_id: str
    as_of: date
    group: str
    period_from: date
    group_size: int
    winnability: str
    winnability_reasons: list[str]
    signals: list[Signal]
    history_months: int = 0
    group_cpv: str | None = None   # CPV prefix of the comparison group (for the market page)
    group_nuts: str | None = None  # NUTS prefix of the comparison group, if any
    group_procedures: str = MIXED_GROUP  # COMPETITIVE, DIRECT or ALL
    # What happened to past tenders that looked like this one (odds.py).
    newcomer_chance_pct: float | None = None
    newcomer_chance_tenders: int = 0
    newcomer_score: float | None = None
    new_since: date | None = None  # awards before this day do not count; None: all loaded awards count
    # The buyer has awarded nothing of this kind (CPV, first four digits) in the
    # period: nobody holds the work, and the odds are measured on such tenders.
    first_purchase: bool = False

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["as_of"] = self.as_of.isoformat()
        data["period_from"] = self.period_from.isoformat()
        data["new_since"] = self.new_since.isoformat() if self.new_since else None
        return data


# --- pure calculations -------------------------------------------------------


def euros(value: Decimal | float) -> str:
    """Greek money format: 12.345 €."""
    return f"{float(value):,.0f}".replace(",", ".") + " €"


def value_shares(items: list[AwardedProcess]) -> ValueShares:
    """Who got the money. A process's value is credited to its supplier only
    when it has exactly one; consortium or multi-lot value stays unallocated,
    never counted in full for every member."""
    total = allocated = Decimal(0)
    by_supplier: dict[uuid.UUID, Decimal] = {}
    for item in items:
        if item.value_net is None or item.value_net <= 0:
            continue
        total += item.value_net
        credits = item.allocations or (
            ((item.supplier_ids[0], item.value_net),) if len(item.supplier_ids) == 1 else ()
        )
        for supplier, value in credits:
            by_supplier[supplier] = by_supplier.get(supplier, Decimal(0)) + value
            allocated += value
    top_supplier, top_value = (max(by_supplier.items(), key=lambda pair: pair[1]) if by_supplier else (None, Decimal(0)))
    return ValueShares(total=total, allocated=allocated, unallocated=total - allocated,
                       top_supplier=top_supplier, top_value=top_value)


def percent(numerator: float, denominator: float) -> float:
    return round(100.0 * numerator / denominator, 1) if denominator else 0.0


def quantiles(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    if len(ordered) == 1:
        only = ordered[0]
        return {"p25": only, "median": only, "p75": only, "min": only, "max": only}
    p25, median, p75 = statistics.quantiles(ordered, n=4, method="inclusive")
    return {"p25": p25, "median": median, "p75": p75, "min": ordered[0], "max": ordered[-1]}


def months_back(day: date, months: int) -> date:
    """First day of the month `months` before the month of `day`."""
    index = day.year * 12 + day.month - 1 - months
    return date(index // 12, index % 12 + 1, 1)


def covered_months_before(as_of: date, monthly_awards: dict[date, int], *, share: float = COVERED_MONTH_SHARE) -> int:
    """Consecutive well-covered months right before `as_of`'s month.

    A month counts as covered when it holds at least `share` of the busiest
    month's awards; the first thin month ends the run (a crawl gap)."""
    if not monthly_awards:
        return 0
    threshold = share * max(monthly_awards.values())
    year, month = as_of.year, as_of.month
    covered = 0
    while True:
        month -= 1
        if month == 0:
            year, month = year - 1, 12
        if monthly_awards.get(date(year, month, 1), 0) < threshold or covered >= 120:
            return covered
        covered += 1


PROCEDURE_LABELS = {
    "DIRECT": "απευθείας ανάθεση",
    "OPEN": "ανοιχτή διαδικασία",
    "SIMPLIFIED": "συνοπτικός διαγωνισμός",
    "RESTRICTED": "κλειστή διαδικασία",
    "NEGOTIATED": "διαπραγμάτευση",
    "NEGOTIATED_NO_NOTICE": "διαπραγμάτευση χωρίς δημοσίευση",
    "OTHER": "άλλη διαδικασία",
}
NON_COMPETITIVE = {"DIRECT", "NEGOTIATED_NO_NOTICE"}


def procedure_category(label: str | None) -> str | None:
    """Group ΚΗΜΔΗΣ procedure labels (Greek, sometimes English) into categories."""
    if not label or not label.strip():
        return None
    # lower(), not casefold(): casefold turns the final sigma "ς" into "σ",
    # so "Απευθείας" would never match "απευθείας".
    text = unicodedata.normalize("NFC", label).lower()
    if "απευθείας" in text or "direct" in text:
        return "DIRECT"
    if "χωρίς προηγούμενη δημοσίευση" in text or "without prior" in text:
        return "NEGOTIATED_NO_NOTICE"
    if "διαπραγμάτευση" in text or "negotiated" in text:
        return "NEGOTIATED"
    if "ανοιχτή" in text or text.strip() == "open":
        return "OPEN"
    if "συνοπτικός" in text:
        return "SIMPLIFIED"
    if "κλειστή" in text or "restricted" in text:
        return "RESTRICTED"
    return "OTHER"


def procedure_group(label: str | None) -> str:
    """Tender or direct award. Without a stated procedure a notice is a tender."""
    return DIRECT_GROUP if procedure_category(label) in NON_COMPETITIVE else COMPETITIVE_GROUP


def likely_competitors(
    group: list[AwardedProcess],
    buyer_winners: set[uuid.UUID],
    *,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Suppliers ranked by wins in the comparison group, then by latest win.

    These are companies that keep winning comparable tenders, not confirmed
    bidders on this one."""
    wins: dict[uuid.UUID, list[date]] = {}
    for item in group:
        for supplier in item.supplier_ids:
            wins.setdefault(supplier, []).append(item.awarded_on)
    total = sum(len(dates) for dates in wins.values())
    ranked = sorted(wins.items(), key=lambda pair: (-len(pair[1]), -max(pair[1]).toordinal()))[:limit]
    return [
        {
            "supplier_id": supplier,
            "wins": len(dates),
            "share_pct": percent(len(dates), total),
            "last_win": max(dates),
            "won_at_buyer": supplier in buyer_winners,
        }
        for supplier, dates in ranked
    ]


STRONG, MODERATE, WEAK, NONE = "STRONG", "MODERATE", "WEAK", "NONE"
REGIONAL_LABELS = {
    STRONG: "ισχυρή τοπική παρουσία",
    MODERATE: "μέτρια τοπική παρουσία",
    WEAK: "ασθενής τοπική παρουσία",
    NONE: "χωρίς τοπική παρουσία",
}


def regional_strength(
    region: CompanyRegion,
    *,
    tender_nuts: str | None,
    wins_at_buyer: int,
) -> tuple[str, list[str]]:
    """Rate how established a competitor is in the tender's region, with the
    facts that decided it. Hard data only: declared base, where its contracts
    are, and its record with this buyer."""
    nuts2 = (tender_nuts or "")[:4] or None
    reasons: list[str] = []
    base = region.declared_nuts or region.registered_nuts
    home_in_region = bool(nuts2 and base and base.startswith(nuts2))
    offices_here = [code for code in region.office_nuts if nuts2 and code.startswith(nuts2)]
    where = " (στην περιφέρεια του διαγωνισμού)" if home_in_region else " (εκτός περιφέρειας)"
    if region.declared_nuts:
        reasons.append(f"Δηλωμένη έδρα στις αναθέσεις: {region.declared_nuts}" + (where if nuts2 else ""))
    elif region.gemi_place:
        code = f", {region.registered_nuts}" if region.registered_nuts else ""
        reasons.append(f"Έδρα στο ΓΕΜΗ: {region.gemi_place}{code}" + (where if nuts2 and base else ""))
    else:
        reasons.append("Έδρα άγνωστη")
    share = percent(region.awards_in_region, region.awards) if region.awards else 0.0
    if nuts2 and region.awards:
        reasons.append(f"{region.awards_in_region} από {region.awards} αναθέσεις του ({share:.0f}%) στην περιφέρεια {nuts2}")
    if wins_at_buyer:
        reasons.append(f"νίκες σε αυτόν τον φορέα: {wins_at_buyer}")
    # R-04: an office in the region, as listed on the company's own website.
    if offices_here and not home_in_region:
        reasons.append(f"Γραφείο στην περιφέρεια κατά τον ιστότοπό της ({', '.join(offices_here[:3])})")
    # R-05: coverage by a regional publisher of the tender's region.
    if nuts2 and region.media_in_region:
        reasons.append(f"Αναφορές σε τοπικά μέσα της περιφέρειας: {region.media_in_region}")
    present = home_in_region or bool(offices_here)

    if (present and (share >= 50 or wins_at_buyer >= 1)) or (share >= 70 and wins_at_buyer >= 2):
        rating = STRONG
    elif present or share >= 40 or wins_at_buyer >= 1 or region.media_in_region >= 2:
        rating = MODERATE
    elif region.awards_in_region > 0:
        rating = WEAK
    else:
        rating = NONE
    return rating, reasons


def procedure_mix(history: list[AwardedProcess]) -> tuple[Counter[str], int]:
    categories: Counter[str] = Counter(
        category for item in history if (category := procedure_category(item.procedure_type))
    )
    return categories, sum(categories.values())


def repeat_direct_awards(history: list[AwardedProcess]) -> tuple[uuid.UUID | None, int, int, int]:
    """Top supplier by direct awards from this buyer, its count, all direct
    awards, and how many suppliers received two or more."""
    direct: Counter[uuid.UUID] = Counter()
    for item in history:
        if procedure_category(item.procedure_type) == "DIRECT":
            for supplier in item.supplier_ids:
                direct[supplier] += 1
    if not direct:
        return None, 0, 0, 0
    top, count = direct.most_common(1)[0]
    total = sum(1 for item in history if procedure_category(item.procedure_type) == "DIRECT")
    return top, count, total, sum(1 for value in direct.values() if value >= 2)


def incumbent_streak(history: list[AwardedProcess]) -> tuple[uuid.UUID | None, int, int]:
    """Latest winner, how many award dates in a row went only to it, and its total wins.

    Dates, not records: one decision split into six awards on the same day is
    one win in a row. `history` is the buyer's comparable awards, any order."""
    by_day: dict[date, list[AwardedProcess]] = {}
    for item in history:
        if item.supplier_ids:
            by_day.setdefault(item.awarded_on, []).append(item)
    if not by_day:
        return None, 0, 0
    days = sorted(by_day, reverse=True)

    def streak(supplier: uuid.UUID) -> int:
        count = 0
        for day in days:
            if any(supplier not in item.supplier_ids for item in by_day[day]):
                break
            count += 1
        return count

    wins = Counter(supplier for items in by_day.values() for item in items for supplier in set(item.supplier_ids))
    latest = max(
        {supplier for item in by_day[days[0]] for supplier in item.supplier_ids},
        key=lambda supplier: (streak(supplier), wins[supplier], str(supplier)),
    )
    return latest, streak(latest), wins[latest]


def newcomer_wins(
    group: list[AwardedProcess],
    first_award_by_pair: dict[tuple[uuid.UUID, uuid.UUID], date],
) -> int:
    """Group awards won only by suppliers that had never won from that buyer before."""
    count = 0
    for item in group:
        if item.buyer_entity_id is None or not item.supplier_ids:
            continue
        if all(
            first_award_by_pair.get((item.buyer_entity_id, supplier), item.awarded_on) >= item.awarded_on
            for supplier in item.supplier_ids
        ):
            count += 1
    return count


def winner_shares(group: list[AwardedProcess]) -> tuple[int, uuid.UUID | None, float, float]:
    """Distinct winners, top winner, its share of awards (%) and HHI by award count."""
    wins: Counter[uuid.UUID] = Counter()
    for item in group:
        for supplier in item.supplier_ids:
            wins[supplier] += 1
    total = sum(wins.values())
    if not total:
        return 0, None, 0.0, 0.0
    top_supplier, top_wins = wins.most_common(1)[0]
    hhi = sum((100.0 * count / total) ** 2 for count in wins.values())
    return len(wins), top_supplier, percent(top_wins, total), round(hhi, 0)


def classify_winnability(
    odds: Odds | None, *, incumbent: str | None, streak: int, history_months: int,
    first_purchase: bool = False,
) -> tuple[str, list[str]]:
    """OPEN, CONTESTED or LOCKED for a company new to this buyer, and why."""
    if odds is None:
        return UNKNOWN, ["Δεν υπάρχουν αρκετές συγκρίσιμες αναθέσεις για εκτίμηση του ανταγωνισμού."]
    alike = "όπου ο φορέας ανέθετε τέτοιο αντικείμενο πρώτη φορά" if odds.first_purchase else "με παρόμοια εικόνα"
    chance = (
        f"Σε {odds.tenders} παλιότερους διαγωνισμούς {alike}, εταιρείες νέες για τον φορέα "
        f"κέρδισαν {in_words(odds.newcomer_pct)}."
    )
    if odds.newcomer_pct < LOCKED_BELOW:
        band, reason = LOCKED, f"Σχεδόν κλειστή πόρτα για νέο προμηθευτή. {chance}"
    elif odds.newcomer_pct < OPEN_FROM:
        band, reason = CONTESTED, f"Δύσκολο για νέο προμηθευτή. {chance}"
    else:
        band, reason = OPEN, f"Ανοιχτό σε νέους προμηθευτές. {chance}"
    reasons = [reason]
    if first_purchase:
        reasons.append("Ο φορέας δεν έχει αναθέσει ξανά τέτοιο αντικείμενο στο διάστημα που εξετάσαμε: "
                       "δεν υπάρχει τωρινός ανάδοχος.")
    if incumbent and streak >= LONG_STREAK:
        reasons.append(f"Τις τελευταίες {streak} φορές ο φορέας ανέθεσε κάτι παρόμοιο στον ίδιο: {incumbent}.")
    if history_months < FULL_HISTORY_MONTHS:
        reasons.append(
            f"Η εκτίμηση βασίζεται σε ιστορικό {history_months} μηνών· «νέα» σημαίνει χωρίς ανάθεση από τον φορέα "
            "σε αυτό το διάστημα."
        )
    return band, reasons


def _insufficient(code: str, sample: int, minimum: int) -> Signal:
    return Signal(
        code=code,
        status=INSUFFICIENT_DATA,
        explanation=f"Ανεπαρκή δεδομένα (δείγμα {sample}, ελάχιστο {minimum}).",
        sample=sample,
    )


def display_name(value: str | None) -> str:
    """ΚΗΜΔΗΣ writes sole traders as "SURNAME,,NAME,FATHER"; show plain words."""
    if not value:
        return "άγνωστος ανάδοχος"
    return " ".join(value.replace(",", " ").split())


def is_first_purchase(target: dict[str, Any], buyer_comparable: list[AwardedProcess]) -> bool:
    """The buyer is known and has awarded nothing of this kind (same CPV class) in the period."""
    return bool(target.get("buyer_entity_id") and target.get("cpv_prefix_4")) and not buyer_comparable


def build_signals(
    *,
    target: dict[str, Any],
    group: list[AwardedProcess],
    buyer_history: list[AwardedProcess],
    buyer_comparable: list[AwardedProcess],
    first_award_by_pair: dict[tuple[uuid.UUID, uuid.UUID], date],
    names: dict[uuid.UUID, str],
    min_sample: int = DEFAULT_MIN_SAMPLE,
    history_months: int = DEFAULT_MIN_HISTORY_MONTHS,
    min_history_months: int = DEFAULT_MIN_HISTORY_MONTHS,
    buyer_tenders: list[TenderRecord] | None = None,
    competitor_regions: dict[uuid.UUID, CompanyRegion] | None = None,
    procedures: str = COMPETITIVE_GROUP,
) -> tuple[list[Signal], str, list[str], Odds | None]:
    """All signals for one tender from already-selected rows. Pure; no I/O."""
    signals: list[Signal] = []

    def name(entity_id: uuid.UUID | None) -> str:
        return display_name(names.get(entity_id)) if entity_id else display_name(None)

    # W-01 incumbent at this buyer, same CPV.
    incumbent, run, total = incumbent_streak(buyer_comparable)
    if incumbent is None:
        signals.append(Signal("W-01", INSUFFICIENT_DATA, "Ο φορέας δεν έχει προηγούμενες συγκρίσιμες αναθέσεις.", 0))
    else:
        signals.append(Signal(
            "W-01", COMPUTABLE,
            f"Τελευταίος ανάδοχος του φορέα σε αυτό το αντικείμενο: {name(incumbent)} "
            f"(φορές στη σειρά: {run} · αναθέσεις συνολικά: {total} από {len(buyer_comparable)}).",
            len(buyer_comparable),
            {"supplier_id": str(incumbent), "supplier_name": name(incumbent), "streak": run, "wins": total},
        ))

    # W-02 market openness and W-03 newcomer win rate in the comparison group.
    distinct, top, top_share, hhi = winner_shares(group)
    newcomer_rate: float | None = None
    short_history = history_months < min_history_months
    covered = (
        f"καλύπτει μόνο {history_months} {'μήνα' if history_months == 1 else 'μήνες'} πριν από τον διαγωνισμό"
        if history_months else "δεν καλύπτει τους μήνες πριν από τον διαγωνισμό"
    )
    history_note = (
        f"Το φορτωμένο ιστορικό αναθέσεων {covered}· "
        f"χρειάζονται τουλάχιστον {min_history_months} για αξιόπιστη εκτίμηση."
    )
    since = f" στους {history_months} μήνες ιστορικού" if history_months < FULL_HISTORY_MONTHS else ""
    if len(group) < min_sample:
        signals.append(_insufficient("W-02", len(group), min_sample))
        signals.append(_insufficient("W-03", len(group), min_sample))
    else:
        money = value_shares(group)
        money_text = (
            f" Σε αξία, ο μεγαλύτερος ({name(money.top_supplier)}) πήρε το {money.top_share_pct:.0f}% "
            f"({euros(money.top_value)} από {euros(money.total)}"
            + (f"· {euros(money.unallocated)} σε κοινοπραξίες ή πολλαπλούς αναδόχους χωρίς κατανομή)." if money.unallocated else ").")
            if money.total > 0 and money.top_supplier else ""
        )
        signals.append(Signal(
            "W-02", COMPUTABLE,
            f"{distinct} διαφορετικοί ανάδοχοι σε {len(group)} συγκρίσιμες αναθέσεις· "
            f"ο μεγαλύτερος σε πλήθος ({name(top)}) κέρδισε το {top_share:.0f}%.{money_text}",
            len(group),
            {"distinct_winners": distinct, "top_supplier_id": str(top) if top else None,
             "top_supplier_name": name(top), "top_share_pct": top_share, "hhi": hhi,
             "value_total": str(money.total), "value_top_supplier_id": str(money.top_supplier) if money.top_supplier else None,
             "value_top_supplier_name": name(money.top_supplier) if money.top_supplier else None,
             "value_top_share_pct": money.top_share_pct, "value_unallocated_pct": money.unallocated_pct},
        ))
        if short_history:
            signals.append(Signal("W-03", INSUFFICIENT_DATA, history_note, len(group),
                                  {"history_months": history_months}))
        else:
            newcomers = newcomer_wins(group, first_award_by_pair)
            newcomer_rate = percent(newcomers, len(group))
            signals.append(Signal(
                "W-03", COMPUTABLE,
                f"Νέοι προμηθευτές (χωρίς προηγούμενη ανάθεση από τον ίδιο φορέα{since}) κέρδισαν "
                f"{newcomers} από {len(group)} ({newcomer_rate:.0f}%).",
                len(group),
                {"newcomer_wins": newcomers, "newcomer_rate_pct": newcomer_rate},
            ))

    # W-04 number of bids.
    bids = [float(item.max_bids) for item in group if item.max_bids is not None]
    if len(bids) < min_sample:
        signals.append(_insufficient("W-04", len(bids), min_sample))
    else:
        q = quantiles(bids)
        signals.append(Signal(
            "W-04", COMPUTABLE,
            f"Διάμεσος αριθμός προσφορών {q['median']:.0f} (εύρος {q['min']:.0f}–{q['max']:.0f}, "
            f"{len(bids)} συμβάσεις).",
            len(bids), q,
        ))

    # B-01 buyer concentration over all its awards.
    b_distinct, b_top, b_share, _ = winner_shares(buyer_history)
    if len(buyer_history) < min_sample:
        signals.append(_insufficient("B-01", len(buyer_history), min_sample))
    else:
        b_money = value_shares(buyer_history)
        if b_money.total > 0 and b_money.top_supplier is not None:
            text = (
                f"Ο φορέας έδωσε το {b_money.top_share_pct:.0f}% της αξίας των αναθέσεών του σε έναν ανάδοχο "
                f"({name(b_money.top_supplier)}: {euros(b_money.top_value)} από {euros(b_money.total)}"
                + (f"· {euros(b_money.unallocated)} χωρίς κατανομή" if b_money.unallocated else "")
                + f"). Σε πλήθος, ο μεγαλύτερος ({name(b_top)}) πήρε το {b_share:.0f}% των "
                f"{len(buyer_history)} αναθέσεων· {b_distinct} διαφορετικοί ανάδοχοι."
            )
        else:
            text = (
                f"Ο μεγαλύτερος ανάδοχος του φορέα ({name(b_top)}) πήρε το {b_share:.0f}% των "
                f"{len(buyer_history)} αναθέσεών του· {b_distinct} διαφορετικοί ανάδοχοι."
            )
        signals.append(Signal(
            "B-01", COMPUTABLE, text, len(buyer_history),
            {"top_supplier_id": str(b_top) if b_top else None, "top_supplier_name": name(b_top),
             "top_share_pct": b_share, "distinct_suppliers": b_distinct,
             "value_total": str(b_money.total),
             "value_top_supplier_id": str(b_money.top_supplier) if b_money.top_supplier else None,
             "value_top_supplier_name": name(b_money.top_supplier) if b_money.top_supplier else None,
             "value_top_share_pct": b_money.top_share_pct, "value_unallocated_pct": b_money.unallocated_pct},
        ))

    # B-03 payment speed of the buyer versus the group.
    buyer_delays = [float(item.payment_delay_days) for item in buyer_history if item.payment_delay_days is not None]
    group_delays = [float(item.payment_delay_days) for item in group if item.payment_delay_days is not None]
    if len(buyer_delays) < min_sample:
        signals.append(_insufficient("B-03", len(buyer_delays), min_sample))
    else:
        buyer_median = statistics.median(buyer_delays)
        group_median = statistics.median(group_delays) if len(group_delays) >= min_sample else None
        comparison = f" (ομάδα σύγκρισης: {group_median:.0f})" if group_median is not None else ""
        signals.append(Signal(
            "B-03", COMPUTABLE,
            f"Διάμεσος χρόνος από τη σύμβαση έως την πρώτη πληρωμή: {buyer_median:.0f} ημέρες{comparison}.",
            len(buyer_delays),
            {"buyer_median_days": buyer_median, "group_median_days": group_median},
        ))

    # P-01 award discount against budget; awards that only repeat the budget are left out.
    discounts = [
        float(item.discount) * 100 for item in group
        if item.discount is not None and Decimal("-1") < item.discount < Decimal("1")
    ]
    at_budget = sum(1 for item in group if item.at_budget)
    if len(discounts) < min_sample:
        signals.append(_insufficient("P-01", len(discounts), min_sample))
    else:
        q = {**quantiles(discounts), "at_budget": at_budget,
             "at_budget_pct": percent(at_budget, at_budget + len(discounts))}
        left_out = (
            f" Σε άλλους {at_budget} η κατακύρωση γράφει ακριβώς τον προϋπολογισμό (συχνά αντιγραμμένο) "
            "και δεν μετρήθηκαν." if at_budget else ""
        )
        signals.append(Signal(
            "P-01", COMPUTABLE,
            f"Οι ανάδοχοι κέρδισαν με {q['p25']:.0f}–{q['p75']:.0f}% κάτω από τον προϋπολογισμό "
            f"(διάμεσος {q['median']:.0f}%, {len(discounts)} διαγωνισμοί).{left_out}",
            len(discounts), q,
        ))

    # T-01 submission window versus the group.
    windows = [float(item.window_days) for item in group if item.window_days is not None and item.window_days >= 0]
    own_window = target.get("submission_window_days")
    if own_window is not None and own_window < 0:
        own_window = None  # inconsistent publication data; never shown as a deadline
    if own_window is None and len(windows) >= min_sample:
        signals.append(Signal(
            "T-01", INSUFFICIENT_DATA,
            "Η προθεσμία του διαγωνισμού δεν προκύπτει με συνέπεια από τα δημοσιευμένα στοιχεία.",
            len(windows),
        ))
    elif own_window is None or len(windows) < min_sample:
        signals.append(_insufficient("T-01", len(windows), min_sample))
    else:
        median_window = statistics.median(windows)
        short = own_window < 0.6 * median_window
        signals.append(Signal(
            "T-01", COMPUTABLE,
            f"Προθεσμία {own_window} ημερών έναντι διάμεσου {median_window:.0f} σε συγκρίσιμους διαγωνισμούς"
            + (" — ασυνήθιστα σύντομη, αξίζει έλεγχο." if short else "."),
            len(windows),
            {"window_days": own_window, "group_median_days": median_window, "unusually_short": short},
        ))

    buyer_tenders = buyer_tenders or []

    # W-06 likely competitors: who keeps winning comparable tenders.
    if len(group) < min_sample:
        signals.append(_insufficient("W-06", len(group), min_sample))
    else:
        buyer_winners = {supplier for item in buyer_history for supplier in item.supplier_ids}
        buyer_wins = Counter(supplier for item in buyer_history for supplier in item.supplier_ids)
        rivals = likely_competitors(group, buyer_winners)
        regions = competitor_regions or {}
        for rival in rivals:
            region = regions.get(rival["supplier_id"], CompanyRegion(rival["supplier_id"]))
            rating, region_reasons = regional_strength(
                region, tender_nuts=target.get("nuts_code"), wins_at_buyer=buyer_wins[rival["supplier_id"]],
            )
            rival.update(regional_rating=rating, regional_reasons=region_reasons,
                         website=region.website, website_verified=region.website_verified,
                         declared_nuts=region.declared_nuts,
                         certifications=list(region.certifications), office_nuts=list(region.office_nuts),
                         media={"mentions": region.media_mentions, "in_region": region.media_in_region,
                                "disputes": region.media_disputes})
        parts = [
            f"{name(r['supplier_id'])} ({r['wins']} νίκες, τελευταία {r['last_win']:%d/%m/%Y}, "
            f"{REGIONAL_LABELS[r['regional_rating']]}"
            + (", έχει κερδίσει και σε αυτόν τον φορέα)" if r["won_at_buyer"] else ")")
            for r in rivals
        ]
        signals.append(Signal(
            "W-06", COMPUTABLE,
            "Εταιρείες που κερδίζουν συχνότερα συγκρίσιμους διαγωνισμούς (όχι επιβεβαιωμένοι "
            "προσφέροντες σε αυτόν): " + "· ".join(parts) + ".",
            len(group),
            {"competitors": [
                {**r, "supplier_id": str(r["supplier_id"]), "supplier_name": name(r["supplier_id"]),
                 "last_win": r["last_win"].isoformat()}
                for r in rivals
            ]},
        ))

    # B-02 procedure mix and repeat direct awards at this buyer.
    categories, known = procedure_mix(buyer_history)
    if known < min_sample:
        signals.append(_insufficient("B-02", known, min_sample))
    else:
        direct_share = percent(sum(categories[c] for c in NON_COMPETITIVE), known)
        top_direct, top_count, direct_total, repeaters = repeat_direct_awards(buyer_history)
        mix = ", ".join(
            f"{PROCEDURE_LABELS[category]} {percent(count, known):.0f}%"
            for category, count in categories.most_common()
        )
        repeat_text = (
            f" Συχνότερος ανάδοχος απευθείας αναθέσεων: {name(top_direct)} "
            f"({top_count} από {direct_total}· {repeaters} ανάδοχοι με 2 ή περισσότερες)."
            if top_direct is not None and top_count >= 2 else ""
        )
        signals.append(Signal(
            "B-02", COMPUTABLE,
            f"Αναθέσεις του φορέα ανά διαδικασία: {mix}.{repeat_text}",
            known,
            {"categories": dict(categories), "non_competitive_share_pct": direct_share,
             "top_direct_supplier_id": str(top_direct) if top_direct else None,
             "top_direct_supplier_name": name(top_direct) if top_direct else None,
             "top_direct_awards": top_count, "direct_awards": direct_total,
             "repeat_direct_suppliers": repeaters},
        ))

    # B-05 cancellations, only where the source states the flag.
    known_tenders = [tender for tender in buyer_tenders if tender.cancellation_known]
    if len(known_tenders) < min_sample:
        signals.append(_insufficient("B-05", len(known_tenders), min_sample))
    else:
        cancelled = sum(1 for tender in known_tenders if tender.cancelled)
        rate = percent(cancelled, len(known_tenders))
        signals.append(Signal(
            "B-05", COMPUTABLE,
            f"Ακυρώθηκαν {cancelled} από {len(known_tenders)} διαγωνισμούς του φορέα ({rate:.0f}%).",
            len(known_tenders),
            {"cancelled": cancelled, "rate_pct": rate},
        ))

    # B-06 the buyer's usual submission window versus the group.
    buyer_windows = [float(t.window_days) for t in buyer_tenders if t.window_days is not None and t.window_days >= 0]
    if len(buyer_windows) < min_sample:
        signals.append(_insufficient("B-06", len(buyer_windows), min_sample))
    else:
        buyer_median = statistics.median(buyer_windows)
        group_median = statistics.median(windows) if len(windows) >= min_sample else None
        comparison = f" έναντι {group_median:.0f} σε συγκρίσιμους διαγωνισμούς" if group_median is not None else ""
        signals.append(Signal(
            "B-06", COMPUTABLE,
            f"Ο φορέας δίνει συνήθως {buyer_median:.0f} ημέρες για υποβολή προσφορών{comparison} "
            f"({len(buyer_windows)} διαγωνισμοί).",
            len(buyer_windows),
            {"buyer_median_days": buyer_median, "group_median_days": group_median},
        ))

    # B-07 newcomer-friendliness of this buyer across all its awards.
    buyer_rate: float | None = None
    if short_history:
        signals.append(Signal("B-07", INSUFFICIENT_DATA, history_note, len(buyer_history),
                              {"history_months": history_months}))
    elif len(buyer_history) < min_sample:
        signals.append(_insufficient("B-07", len(buyer_history), min_sample))
    else:
        newcomers = newcomer_wins(buyer_history, first_award_by_pair)
        rate = buyer_rate = percent(newcomers, len(buyer_history))
        signals.append(Signal(
            "B-07", COMPUTABLE,
            f"Σε αυτόν τον φορέα, νέοι προμηθευτές{since} κέρδισαν {newcomers} από {len(buyer_history)} "
            f"αναθέσεις ({rate:.0f}%).",
            len(buyer_history),
            {"newcomer_wins": newcomers, "newcomer_rate_pct": rate},
        ))

    if short_history:
        return signals, UNKNOWN, [history_note], None
    first_purchase = is_first_purchase(target, buyer_comparable)
    odds = estimate(group_newcomer_pct=newcomer_rate, buyer_newcomer_pct=buyer_rate, streak=run,
                    procedures=procedures, history_months=history_months, first_purchase=first_purchase)
    winnability, reasons = classify_winnability(
        odds, incumbent=name(incumbent) if incumbent else None, streak=run, history_months=history_months,
        first_purchase=first_purchase,
    )
    return signals, winnability, reasons, odds


# --- what the winner offered ------------------------------------------------

# A contract this far below a budget-valued award shows the real price; below
# a fifth of the budget it is more likely a part of the tender (one lot).
CONTRACT_PRICE_RANGE = (Decimal("0.2"), Decimal("0.995"))


def price_discount(
    estimated: Decimal | None, awarded: Decimal | None, contract: Decimal | None,
) -> tuple[Decimal | None, bool]:
    """The winner's discount against the budget, and whether the award only
    repeats the budget. Half the awards in the data state exactly the budget;
    many are the budget copied into the award (the signed contract is often
    far lower), so they are not counted as prices. When the contract is lower,
    its price is the discount."""
    if not estimated or estimated <= 0 or not awarded or awarded <= 0:
        return None, False
    if awarded != estimated:
        return round((estimated - awarded) / estimated, 4), False
    low, high = CONTRACT_PRICE_RANGE
    if contract and estimated * low < contract < estimated * high:
        return round((estimated - contract) / estimated, 4), False
    return None, True


# --- database access ---------------------------------------------------------

_TARGET_SQL = sa.text(
    """
    SELECT process_id, buyer_entity_id, cpv_prefix_4, nuts_code, submission_window_days, procedure_type,
           COALESCE(notice_published_on, first_award_on, first_contract_on) AS reference_date
    FROM process_rollups WHERE process_id = :process_id
    """
)

_AWARDED_SQL = """
    SELECT process_id, buyer_entity_id, supplier_entity_ids,
           COALESCE(first_award_on, first_contract_on) AS awarded_on,
           max_bids_submitted, estimated_value_net, awarded_value_net, first_contract_value_net,
           submission_window_days,
           days_contract_to_first_payment, procedure_type,
           COALESCE(valued_total_net, awarded_value_net, first_contract_value_net) AS value_net,
           allocated_supplier_ids, allocated_values_net
    FROM process_rollups
    WHERE supplier_count > 0
      AND COALESCE(first_award_on, first_contract_on) >= :period_from
      AND COALESCE(first_award_on, first_contract_on) < :as_of
      AND process_id <> :process_id
      AND {condition}
"""


_MONTHLY_AWARDS_SQL = sa.text(
    """
    SELECT date_trunc('month', COALESCE(first_award_on, first_contract_on))::date AS month, count(*) AS awards
    FROM process_rollups WHERE supplier_count > 0 GROUP BY 1
    """
)
# process_rollups is rebuilt with a plain REFRESH (services/analytics/refresh.py),
# which always writes a new file: its file number says whether it changed.
_ROLLUPS_VERSION_SQL = sa.text("SELECT pg_relation_filenode('process_rollups')")
_monthly_awards_cache: tuple[int, dict[date, int]] | None = None


async def monthly_awards(conn: AsyncConnection) -> dict[date, int]:
    """Awards per month in the whole market, for the coverage checks.

    It reads every row of process_rollups (half a second on the server) and
    only changes when the view is rebuilt at night, so it is kept here until
    the next rebuild instead of being counted again for every tender page."""
    global _monthly_awards_cache
    version = (await conn.execute(_ROLLUPS_VERSION_SQL)).scalar_one()
    if _monthly_awards_cache is not None and _monthly_awards_cache[0] == version:
        return dict(_monthly_awards_cache[1])
    counts = {row.month: row.awards for row in (await conn.execute(_MONTHLY_AWARDS_SQL)).all()}
    if version is not None:
        _monthly_awards_cache = (version, counts)
    return dict(counts)


def _row_to_awarded(row: Any) -> AwardedProcess:
    discount, at_budget = price_discount(row.estimated_value_net, row.awarded_value_net, row.first_contract_value_net)
    return AwardedProcess(
        process_id=row.process_id,
        buyer_entity_id=row.buyer_entity_id,
        awarded_on=row.awarded_on,
        # Some buyers enter themselves as the supplier; that is not a winner.
        supplier_ids=tuple(s for s in row.supplier_entity_ids or () if s != row.buyer_entity_id),
        max_bids=row.max_bids_submitted,
        discount=discount,
        at_budget=at_budget,
        window_days=row.submission_window_days,
        payment_delay_days=row.days_contract_to_first_payment,
        procedure_type=row.procedure_type,
        value_net=row.value_net,
        allocations=tuple(zip(row.allocated_supplier_ids or (), row.allocated_values_net or ())),
    )


_BUYER_TENDERS_SQL = sa.text(
    """
    SELECT process_id, procedure_type, submission_window_days, cancellation_known, cancelled
    FROM process_rollups
    WHERE buyer_entity_id = :buyer AND notice_published_on >= :period_from AND notice_published_on < :as_of
      AND process_id <> :process_id
    """
)


_COMPETITOR_AWARDS_SQL = sa.text(
    """
    SELECT supplier_id, count(*) AS awards,
           count(*) FILTER (WHERE CAST(:nuts2 AS text) IS NOT NULL AND left(nuts_code, 4) = :nuts2) AS in_region
    FROM process_rollups, unnest(supplier_entity_ids) AS supplier_id
    -- "&&" lets the planner use ix_process_rollups_suppliers (GIN) instead of
    -- unpacking every winner list of the period.
    WHERE supplier_entity_ids && CAST(:ids AS uuid[])
      AND supplier_id = ANY(:ids)
      AND COALESCE(first_award_on, first_contract_on) >= :period_from
      AND COALESCE(first_award_on, first_contract_on) < :as_of
    GROUP BY 1
    """
)
_DECLARED_NUTS_SQL = sa.text(
    """
    SELECT DISTINCT ON (ap.entity_id) ap.entity_id, ap.nuts_code
    FROM act_parties ap JOIN procurement_acts a ON a.id = ap.act_id
    WHERE ap.entity_id = ANY(:ids) AND ap.nuts_code IS NOT NULL
      AND (a.submission_date IS NULL OR a.submission_date < :as_of)
    GROUP BY ap.entity_id, ap.nuts_code
    ORDER BY ap.entity_id, count(*) DESC, ap.nuts_code
    """
)
_GEMI_PLACE_SQL = sa.text(
    """
    SELECT c.entity_id, c.website, c.municipality, c.region, p.nuts_code AS registered_nuts
    FROM entity_company_snapshots c
    LEFT JOIN postal_code_nuts p ON p.postal_code = regexp_replace(c.postal_code, '[^0-9]', '', 'g')
    WHERE c.is_current AND c.entity_id = ANY(:ids)
    """
)


_WEBSITE = re.compile(r"(?:https?://)?(?:[a-z0-9-]+\.)+[a-z]{2,}(?:/[^\s()]*)?", re.IGNORECASE)


def clean_website(value: str | None) -> str | None:
    """ΓΕΜΗ website fields can hold notes or several addresses; keep the first."""
    if not value:
        return None
    match = _WEBSITE.search(value)
    if not match:
        return None
    url = match.group(0)
    return url if url.lower().startswith(("http://", "https://")) else f"https://{url}"


async def _competitor_regions(
    conn: AsyncConnection, ids: list[uuid.UUID], *, nuts2: str | None, as_of: date, period_from: date,
) -> dict[uuid.UUID, CompanyRegion]:
    awards = {row.supplier_id: row for row in (await conn.execute(
        _COMPETITOR_AWARDS_SQL, {"ids": ids, "nuts2": nuts2, "as_of": as_of, "period_from": period_from})).all()}
    declared = {row.entity_id: row.nuts_code for row in (await conn.execute(
        _DECLARED_NUTS_SQL, {"ids": ids, "as_of": as_of})).all()}
    gemi = {row.entity_id: row for row in (await conn.execute(_GEMI_PLACE_SQL, {"ids": ids})).all()}
    web = await load_web_presence(conn, ids, nuts2=nuts2, as_of=as_of)
    regions: dict[uuid.UUID, CompanyRegion] = {}
    for supplier in ids:
        place = gemi.get(supplier)
        place_text = ", ".join(p for p in ((place.municipality, place.region) if place else ()) if p) or None
        row = awards.get(supplier)
        presence = web.get(supplier)
        regions[supplier] = CompanyRegion(
            supplier_id=supplier,
            declared_nuts=declared.get(supplier),
            gemi_place=place_text,
            registered_nuts=place.registered_nuts if place else None,
            website=(presence.website if presence and presence.website else None)
            or (clean_website(place.website) if place else None),
            awards=row.awards if row else 0,
            awards_in_region=row.in_region if row else 0,
            office_nuts=presence.office_nuts if presence else (),
            certifications=presence.certifications if presence else (),
            website_verified=bool(presence and presence.website),
            media_mentions=presence.media_mentions if presence else 0,
            media_in_region=presence.media_in_region if presence else 0,
            media_disputes=presence.media_disputes if presence else 0,
        )
    return regions


async def _awarded(conn: AsyncConnection, condition: str, params: dict[str, Any]) -> list[AwardedProcess]:
    rows = (await conn.execute(sa.text(_AWARDED_SQL.format(condition=condition)), params)).all()
    return [item for item in map(_row_to_awarded, rows) if item.supplier_ids]


async def compute_bid_signals(
    conn: AsyncConnection,
    process_id: uuid.UUID,
    *,
    as_of: date | None = None,
    years: int = DEFAULT_YEARS,
    min_sample: int = DEFAULT_MIN_SAMPLE,
    min_history_months: int = DEFAULT_MIN_HISTORY_MONTHS,
    all_history: bool = False,
    procedure_hint: str | None = None,
) -> BidSignals | None:
    """Signals for one process as of a date.

    Only well-covered months count, and only as many as the newcomer odds were
    calibrated for; `all_history` drops that second limit (to calibrate).
    `procedure_hint` stands in for a procedure the process does not state yet
    (a request for funds that will most likely become a direct award)."""
    await calibrations.refresh_if_stale(conn)
    target_row = (await conn.execute(_TARGET_SQL, {"process_id": process_id})).mappings().first()
    if target_row is None:
        return None
    target = dict(target_row)
    as_of = as_of or target["reference_date"] or date.today()
    own_kind = procedure_group(target["procedure_type"] or procedure_hint)
    history_months = covered_months_before(as_of, await monthly_awards(conn))
    if not all_history:
        history_months = usable_months(procedures=own_kind, history_months=history_months)
    new_since = months_back(as_of, history_months) if history_months >= min_history_months else None
    period_from = max(as_of - timedelta(days=365 * years), new_since or date.min)
    base = {"process_id": process_id, "as_of": as_of, "period_from": period_from}
    cpv4 = target["cpv_prefix_4"]
    nuts2 = (target["nuts_code"] or "")[:4] or None

    ladder: list[tuple[str, str, dict[str, Any], str, str | None]] = []
    if cpv4 and nuts2:
        ladder.append((f"CPV {cpv4} · {nuts2}", "cpv_prefix_4 = :cpv4 AND left(nuts_code, 4) = :nuts2",
                       {"cpv4": cpv4, "nuts2": nuts2}, cpv4, nuts2))
    if cpv4:
        ladder.append((f"CPV {cpv4} · Ελλάδα", "cpv_prefix_4 = :cpv4", {"cpv4": cpv4}, cpv4, None))
    if cpv4 and nuts2:
        ladder.append((f"CPV {cpv4[:2]} · {nuts2}", "left(cpv_prefix_4, 2) = :cpv2 AND left(nuts_code, 4) = :nuts2",
                       {"cpv2": cpv4[:2], "nuts2": nuts2}, cpv4[:2], nuts2))
    group: list[AwardedProcess] = []
    group_label = "χωρίς CPV"
    group_cpv: str | None = None
    group_nuts: str | None = None
    group_procedures = own_kind
    steps: list[list[AwardedProcess]] = []
    for label, condition, params, ladder_cpv, ladder_nuts in ladder:
        everything = await _awarded(conn, condition, {**base, **params})
        steps.append(everything)
        group = [item for item in everything if procedure_group(item.procedure_type) == own_kind]
        group_label, group_cpv, group_nuts = label, ladder_cpv, ladder_nuts
        if len(group) >= min_sample:
            break
    else:
        for (label, _, _, ladder_cpv, ladder_nuts), everything in zip(ladder, steps):
            if len(everything) >= min_sample:
                group, group_procedures = everything, MIXED_GROUP
                group_label, group_cpv, group_nuts = label, ladder_cpv, ladder_nuts
                break
    if ladder:
        group_label = f"{group_label} · {GROUP_PROCEDURE_LABELS[group_procedures]}"

    buyer = target["buyer_entity_id"]
    buyer_history: list[AwardedProcess] = []
    buyer_comparable: list[AwardedProcess] = []
    buyer_tenders: list[TenderRecord] = []
    if buyer is not None:
        buyer_history = await _awarded(conn, "buyer_entity_id = :buyer", {**base, "buyer": buyer})
        buyer_tenders = [
            TenderRecord(
                process_id=row.process_id, procedure_type=row.procedure_type,
                window_days=row.submission_window_days,
                cancellation_known=bool(row.cancellation_known), cancelled=bool(row.cancelled),
            )
            for row in (await conn.execute(_BUYER_TENDERS_SQL, {**base, "buyer": buyer})).all()
        ]
        if cpv4:
            buyer_comparable = await _awarded(
                conn, "buyer_entity_id = :buyer AND cpv_prefix_4 = :cpv4", {**base, "buyer": buyer, "cpv4": cpv4}
            )

    buyers = sorted(
        {item.buyer_entity_id for item in group if item.buyer_entity_id} | ({buyer} if buyer else set()), key=str
    )
    first_award_by_pair: dict[tuple[uuid.UUID, uuid.UUID], date] = {}
    # Only the winners of these awards are ever looked up (newcomer_wins):
    # without this, one large buyer means reading tens of thousands of rows.
    winners = sorted({s for item in group + buyer_history for s in item.supplier_ids}, key=str)
    if buyers and winners:
        rows = (await conn.execute(sa.text(
            """
            SELECT buyer_entity_id, supplier_id, min(COALESCE(first_award_on, first_contract_on)) AS first_on
            FROM process_rollups, unnest(supplier_entity_ids) AS supplier_id
            WHERE buyer_entity_id = ANY(:buyers)
              AND supplier_entity_ids && CAST(:winners AS uuid[])
              AND supplier_id = ANY(:winners)
              AND COALESCE(first_award_on, first_contract_on) < :as_of
              AND COALESCE(first_award_on, first_contract_on) >= :new_since
            GROUP BY 1, 2
            """
        ), {"buyers": buyers, "winners": winners, "as_of": as_of, "new_since": new_since or date.min})).all()
        first_award_by_pair = {(row.buyer_entity_id, row.supplier_id): row.first_on for row in rows}

    supplier_ids = {s for item in group + buyer_history for s in item.supplier_ids}
    names: dict[uuid.UUID, str] = {}
    if supplier_ids:
        rows = (await conn.execute(
            sa.text("SELECT id, canonical_name FROM entities WHERE id = ANY(:ids)"),
            {"ids": sorted(supplier_ids, key=str)},
        )).all()
        names = {row.id: row.canonical_name for row in rows}

    competitor_regions: dict[uuid.UUID, CompanyRegion] = {}
    rival_ids = [
        r["supplier_id"]
        for r in likely_competitors(group, {s for item in buyer_history for s in item.supplier_ids})
    ]
    if rival_ids:
        competitor_regions = await _competitor_regions(conn, rival_ids, nuts2=nuts2, as_of=as_of,
                                                       period_from=period_from)

    signals, winnability, reasons, odds = build_signals(
        target=target, group=group, buyer_history=buyer_history, buyer_comparable=buyer_comparable,
        first_award_by_pair=first_award_by_pair, names=names, min_sample=min_sample,
        history_months=history_months, min_history_months=min_history_months,
        buyer_tenders=buyer_tenders, competitor_regions=competitor_regions, procedures=own_kind,
    )
    return BidSignals(
        process_id=str(process_id), as_of=as_of, group=group_label, period_from=period_from,
        group_size=len(group), winnability=winnability, winnability_reasons=reasons, signals=signals,
        history_months=history_months, group_cpv=group_cpv, group_nuts=group_nuts,
        group_procedures=group_procedures,
        newcomer_chance_pct=odds.newcomer_pct if odds else None, newcomer_chance_tenders=odds.tenders if odds else 0,
        newcomer_score=odds.score if odds else None, new_since=new_since,
        first_purchase=is_first_purchase(target, buyer_comparable),
    )
