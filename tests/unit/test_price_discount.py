"""The winner's price against the budget, leaving out awards that only repeat the budget."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal as D

from services.analytics.bid_signals import AwardedProcess, price_discount
from services.product.verdict import Answer, _at_what_price


def test_an_award_below_the_budget_is_the_discount() -> None:
    assert price_discount(D("100000"), D("92000"), None) == (D("0.08"), False)
    assert price_discount(D("100000"), D("101000"), None) == (D("-0.01"), False)


def test_an_award_of_exactly_the_budget_is_not_a_price() -> None:
    assert price_discount(D("100000"), D("100000"), None) == (None, True)
    assert price_discount(D("100000"), D("100000"), D("100000")) == (None, True)


def test_a_lower_contract_shows_the_real_price_of_a_budget_valued_award() -> None:
    assert price_discount(D("100000"), D("100000"), D("63000")) == (D("0.37"), False)
    # A contract under a fifth of the budget is more likely one lot: not a price.
    assert price_discount(D("100000"), D("100000"), D("15000")) == (None, True)


def test_nothing_without_a_budget_or_an_award() -> None:
    assert price_discount(None, D("1"), None) == (None, False)
    assert price_discount(D("0"), D("1"), None) == (None, False)
    assert price_discount(D("100"), None, D("90")) == (None, False)


def test_the_price_answer_says_how_many_were_left_out() -> None:
    from datetime import datetime, timezone

    from services.analytics.bid_signals import BidSignals, Signal
    from services.product.verdict import TenderFacts

    signals = BidSignals(
        process_id=str(uuid.uuid4()), as_of=date(2026, 12, 1), group="CPV 7226", period_from=date(2025, 7, 1),
        group_size=40, winnability="OPEN", winnability_reasons=[], history_months=18,
        signals=[Signal("P-01", "COMPUTABLE", "", 30, {"p25": 2.0, "median": 8.0, "p75": 20.0, "at_budget": 25,
                                                      "at_budget_pct": 45.5})],
    )
    answer = _at_what_price(TenderFacts(now=datetime(2026, 12, 20, tzinfo=timezone.utc)), signals)
    assert isinstance(answer, Answer)
    assert "2–20% κάτω από τον προϋπολογισμό (30 διαγωνισμοί)" in answer.answer
    assert "Δεν μετρήθηκαν άλλοι 25" in answer.answer


def test_group_items_carry_the_flag() -> None:
    item = AwardedProcess(process_id=uuid.uuid4(), buyer_entity_id=None, awarded_on=date(2026, 1, 1),
                          supplier_ids=(), at_budget=True)
    assert item.at_budget and item.discount is None
