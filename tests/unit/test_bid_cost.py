"""Per-tender estimates of what an offer costs and what a contract leaves."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from services.product.bid_cost import (
    ASSUMED_MARGIN_PCT,
    DEFAULT_DAY_RATE,
    estimate_cost,
    guarantee_amount,
    guarantee_fee,
    margin_from_accounts,
)
from services.product.verdict import TenderFacts, bid_economics, decide


@pytest.mark.parametrize(("text", "budget", "expected"), [
    # As the reader wrote them for real tenders.
    ("2% της εκτιμώμενης αξίας χωρίς ΦΠΑ, ήτοι 8.000,00 €", 400_000, 8000.0),
    ("12.674,00 € (2% της εκτιμώμενης αξίας χωρίς ΦΠΑ)", 633_700, 12674.0),
    ("ΤΜΗΜΑ 1: 9.464,02 € · ΤΜΗΜΑ 2: 678,81 € · ΤΜΗΜΑ 3: 2.238,06 €", 619_000, 9464.02),
    ("2% της εκτιμώμενης αξίας του/των τμήματος/ων χωρίς ΦΠΑ· για Τμήμα Α 229.824,00 €, για Τμήμα Β 34.800,00 €, "
     "για αμφότερα 264.624,00 €.", 13_231_200, 264624.0),
    ("940€", 47_000, 940.0),
    ("26.940 €", 1_347_000, 26940.0),
    ("Δεν απαιτείται εγγυητική συμμετοχής.", 30_000, 0.0),
    ("Εγγύηση συμμετοχής 2% επί της εκτιμώμενης αξίας προ ΦΠΑ.", 100_000, 2000.0),
    ("", 100_000, None),
    (None, 100_000, None),
    # More than 5% of the contract is a misreading (here the budget itself).
    ("Προϋπολογισμός 100.000,00 €", 100_000, None),
])
def test_the_guarantee_is_read_from_what_the_reader_wrote(text, budget, expected) -> None:
    assert guarantee_amount(text, budget) == (pytest.approx(expected) if expected is not None else None)


def test_the_guarantee_letter_costs_a_bank_fee_while_the_offer_is_valid() -> None:
    assert guarantee_fee(0) == 0
    assert guarantee_fee(8000) == pytest.approx(8000 * 0.02 * 0.75 + 50)


def test_an_open_tender_takes_days_for_the_procedure_the_size_the_pages_and_the_terms() -> None:
    cost = estimate_cost(procedure_category="OPEN", budget_net=400_000, pages_total=200, terms=10,
                         guarantee_text="ήτοι 8.000,00 €")
    assert cost.days == pytest.approx(3 + 4 + 2 + 1)
    assert cost.amount == pytest.approx(10 * DEFAULT_DAY_RATE + 170)
    assert cost.describe() == ("κόστος προσφοράς 1.770 € (περίπου 10 ημέρες εργασίας × 160 € "
                               "και 170 € για την εγγυητική συμμετοχής)")


def test_size_stops_adding_days_and_a_direct_award_is_cheap() -> None:
    huge = estimate_cost(procedure_category="OPEN", budget_net=50_000_000)
    assert huge.days == pytest.approx(3 + 10)
    assert not huge.documents_read and huge.guarantee_fee is None
    assert huge.describe().endswith(", χωρίς ανάγνωση των εγγράφων)")
    direct = estimate_cost(procedure_category="DIRECT", budget_net=20_000, day_rate=200)
    assert direct.amount == pytest.approx((0.5 + 0.2) * 200)
    assert estimate_cost(procedure_category=None, budget_net=None).days == 3


def test_the_margin_is_profit_before_tax_over_all_income_of_the_latest_year() -> None:
    years = [
        {"fiscal_year": 2024, "turnover": 1_000_000, "other_income": 0, "profit_before_tax": 50_000},
        {"fiscal_year": 2025, "turnover": Decimal("1536123.69"), "other_income": Decimal("1551602.73"),
         "profit_before_tax": Decimal("559879.90")},
    ]
    margin = margin_from_accounts(years)
    assert margin.fiscal_year == 2025 and margin.pct == pytest.approx(18.13, abs=0.01)
    assert "κέρδη προ φόρων στο σύνολο των εσόδων σας το 2025" in margin.describe()


def test_without_accounts_or_with_a_loss_the_margin_is_an_assumption() -> None:
    assert margin_from_accounts([]).pct == ASSUMED_MARGIN_PCT
    loss = margin_from_accounts([{"fiscal_year": 2025, "turnover": 100, "other_income": 0, "profit_before_tax": -5}])
    assert loss.fiscal_year is None and "υπόθεση" in loss.describe()


NOW = datetime(2026, 12, 20, 10, tzinfo=timezone.utc)


def _facts(budget_net: str = "10000", **values) -> TenderFacts:
    return TenderFacts(now=NOW, deadline=NOW + timedelta(days=30), budget_net=Decimal(budget_net),
                       procedure="Συνοπτικός διαγωνισμός", field_match=True, **values)


def test_an_estimated_cost_that_eats_the_profit_skips_with_low_certainty() -> None:
    # 5,000 € at 10% leaves 500 €; the offer takes about 5.5 days (888 €).
    cost = estimate_cost(procedure_category="SIMPLIFIED", budget_net=5_000, pages_total=150, terms=20)
    margin = margin_from_accounts([])
    verdict = decide(_facts("5000", cost_estimate=cost, margin_estimate=margin), None)
    assert (verdict.verdict, verdict.decided_by, verdict.certainty) == ("SKIP", "COSTS_MORE_THAN_IT_EARNS", "LOW")
    assert "που εκτιμάμε ότι κοστίζει" in verdict.headline
    worth = next(answer for answer in verdict.answers if answer.key == "worth")
    assert "Εκτίμηση για αυτόν τον διαγωνισμό" in worth.answer and "Διορθώστε τα στο προφίλ σας" in worth.answer


def test_what_the_profile_states_wins_over_the_estimates() -> None:
    cost = estimate_cost(procedure_category="SIMPLIFIED", budget_net=10_000, pages_total=150, terms=20)
    facts = _facts(cost_estimate=cost, margin_estimate=margin_from_accounts([]),
                   bid_cost=Decimal("100"), margin_pct=Decimal("30"))
    economics = bid_economics(facts, None)
    assert economics is not None and not economics.estimated
    assert (economics.cost, economics.profit) == (100.0, pytest.approx(3000.0))
    worth = next(answer for answer in decide(facts, None).answers if answer.key == "worth")
    assert "Εκτίμηση" not in worth.answer
    only_cost = bid_economics(_facts(cost_estimate=cost, margin_estimate=margin_from_accounts([]),
                                     margin_pct=Decimal("30")), None)
    assert only_cost.cost_estimate is cost and only_cost.margin_estimate is None
