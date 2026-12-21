"""What an offer costs and what a won contract leaves, estimated per tender.

Used when the profile does not state them. Both are estimates the owner can
correct in the profile: a fixed cost per offer, the cost of a working day,
or the share of a contract the company keeps.

The cost of an offer is the working days it takes times what a day costs,
plus the bank's fee for the participation guarantee when the tender asks for
one. The days grow with the procedure, the size of the contract (the
technical offer), the documents to read and the terms to document. Every
number below is a stated assumption, not a measurement.

What the company keeps comes from its own filed accounts when they were
read: profit before tax over all its income (turnover and other income), the
latest year. Over turnover alone it would count income that does not come
from contracts. Without accounts, an assumed share is used and said so.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Iterable

# A working day of an employee preparing the offer: salary and employer's
# contributions. Assumed; the owner can set their own in the profile.
DEFAULT_DAY_RATE = 160.0
# What the company keeps from a contract when its accounts were not read.
ASSUMED_MARGIN_PCT = 10.0

# Days for the procedure itself: forms, declarations, the financial offer.
BASE_DAYS = {
    "DIRECT": 0.5,
    "NEGOTIATED_NO_NOTICE": 1.0,
    "SIMPLIFIED": 2.0,
    "OPEN": 3.0,
    "RESTRICTED": 4.0,
    "NEGOTIATED": 4.0,
}
OTHER_BASE_DAYS = 3.0
# The technical offer grows with the contract: a day per 100,000 € net, up to 10.
SIZE_DAYS_PER_EURO = 1 / 100_000
MAX_SIZE_DAYS = 10.0
PAGES_READ_PER_DAY = 100
DAYS_PER_TERM = 0.1  # finding or getting the certificate or declaration for one term
# A bank letter of guarantee: yearly fee on its amount, held while the offer
# is valid, plus the fee for issuing it.
GUARANTEE_FEE_PCT_A_YEAR = 2.0
GUARANTEE_MONTHS = 9
GUARANTEE_ISSUE_FEE = 50.0
# A stated guarantee above this share of the contract is a misreading.
MAX_GUARANTEE_SHARE = 0.05

_EUROS = re.compile(r"(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:,\d{1,2})?)\s*(?:€|ευρώ|EUR)", re.IGNORECASE)
_PERCENT = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")
_NOT_REQUIRED = re.compile(r"δεν\s+(?:απαιτείται|προβλέπεται|ζητείται|υπάρχει)|χωρίς\s+εγγύηση", re.IGNORECASE)


def _number(text: str) -> float:
    return float(text.replace(".", "").replace(",", "."))


def _fmt_days(days: float) -> str:
    rounded = round(days * 2) / 2
    return f"{rounded:g}".replace(".", ",")


def _fmt_euros(value: float) -> str:
    return f"{round(value):,}".replace(",", ".") + " €"


def guarantee_amount(text: str | None, budget_net: float | None) -> float | None:
    """The participation guarantee to bid for the whole tender, from the
    reading; 0 when none is asked; None when not known."""
    if text is None or not text.strip():
        return None
    if _NOT_REQUIRED.search(text):
        return 0.0
    limit = budget_net * MAX_GUARANTEE_SHARE if budget_net else None
    amounts = [_number(match) for match in _EUROS.findall(text)]
    amounts = [value for value in amounts if value > 0 and (limit is None or value <= limit)]
    if amounts:
        return max(amounts)  # with lots, the largest is the amount for all of them
    percents = [_number(match) for match in _PERCENT.findall(text)]
    if percents and budget_net:
        return budget_net * min(percents[0], MAX_GUARANTEE_SHARE * 100) / 100
    return None


def guarantee_fee(amount: float) -> float:
    if amount <= 0:
        return 0.0
    return amount * GUARANTEE_FEE_PCT_A_YEAR / 100 * GUARANTEE_MONTHS / 12 + GUARANTEE_ISSUE_FEE


@dataclass(frozen=True)
class CostEstimate:
    amount: float
    days: float
    day_rate: float
    guarantee_fee: float | None      # None: the documents were not read, so not known
    documents_read: bool

    def describe(self) -> str:
        work = f"περίπου {_fmt_days(self.days)} ημέρες εργασίας × {_fmt_euros(self.day_rate)}"
        if self.guarantee_fee:
            work += f" και {_fmt_euros(self.guarantee_fee)} για την εγγυητική συμμετοχής"
        if not self.documents_read:
            work += ", χωρίς ανάγνωση των εγγράφων"
        return f"κόστος προσφοράς {_fmt_euros(self.amount)} ({work})"


def estimate_cost(
    *, procedure_category: str | None, budget_net: float | None, pages_total: int | None = None,
    terms: int | None = None, guarantee_text: str | None = None, day_rate: float | None = None,
) -> CostEstimate:
    rate = float(day_rate) if day_rate else DEFAULT_DAY_RATE
    days = BASE_DAYS.get(procedure_category or "", OTHER_BASE_DAYS)
    if budget_net:
        days += min(budget_net * SIZE_DAYS_PER_EURO, MAX_SIZE_DAYS)
    documents_read = pages_total is not None
    if pages_total:
        days += pages_total / PAGES_READ_PER_DAY
    if terms:
        days += terms * DAYS_PER_TERM
    fee = None
    if documents_read:
        guarantee = guarantee_amount(guarantee_text, budget_net)
        fee = guarantee_fee(guarantee) if guarantee is not None else None
    return CostEstimate(
        amount=days * rate + (fee or 0.0), days=days, day_rate=rate, guarantee_fee=fee,
        documents_read=documents_read,
    )


@dataclass(frozen=True)
class MarginEstimate:
    pct: float
    fiscal_year: int | None          # None: assumed, no accounts read

    def describe(self) -> str:
        pct = f"{self.pct:.0f}%"
        if self.fiscal_year is None:
            return f"ποσοστό κέρδους {pct} (υπόθεση· οι λογαριασμοί σας δεν έχουν διαβαστεί)"
        return (f"ποσοστό κέρδους {pct} (κέρδη προ φόρων στο σύνολο των εσόδων σας το {self.fiscal_year}, "
                f"από τον ισολογισμό στο ΓΕΜΗ)")


def margin_from_accounts(years: Iterable[dict[str, Any]]) -> MarginEstimate:
    """The latest year with income and a profit; else the assumption."""
    for year in sorted(years, key=lambda row: row["fiscal_year"], reverse=True):
        income = sum(float(year.get(key) or 0) for key in ("turnover", "other_income"))
        profit = year.get("profit_before_tax")
        if income <= 0 or profit is None:
            continue
        pct = float(profit) / income * 100
        if pct <= 0:
            break  # a loss says nothing about what a contract leaves
        return MarginEstimate(pct=min(pct, 60.0), fiscal_year=int(year["fiscal_year"]))
    return MarginEstimate(pct=ASSUMED_MARGIN_PCT, fiscal_year=None)


def to_decimal(value: float) -> Decimal:
    return Decimal(str(round(value, 2)))
