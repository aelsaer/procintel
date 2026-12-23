"""The chat's price check: discounts of similar past tenders as winning prices for
this budget, a buyer record only from enough priced tenders, and the past tenders
closest in size shown first."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from services.analytics.bid_signals import AwardedProcess
from services.analytics.price_check import BUYER_MIN_SAMPLE, closest_in_size, prices_for, summarize


def _awarded(discount: str | None, *, day: int = 1, value: str = "50000", bids: int | None = 3,
             at_budget: bool = False) -> AwardedProcess:
    return AwardedProcess(process_id=uuid.uuid4(), buyer_entity_id=None, awarded_on=date(2026, 1, day),
                          supplier_ids=(uuid.uuid4(),), max_bids=bids,
                          discount=Decimal(discount) if discount is not None else None, at_budget=at_budget,
                          value_net=Decimal(value))


def test_discounts_become_winning_prices_for_the_budget():
    prices = prices_for(Decimal("200000"), {"p25": 5.0, "median": 10.0, "p75": 20.0})
    # The larger discount is the lower price.
    assert prices == {"low": 160_000, "median": 180_000, "high": 190_000}
    assert prices_for(None, {"p25": 5.0, "median": 10.0, "p75": 20.0}) is None
    assert prices_for(Decimal("200000"), None) is None


def test_summary_needs_enough_priced_tenders():
    items = [_awarded(value) for value in ("0.05", "0.10", "0.20")] + [_awarded(None, at_budget=True)]
    summary = summarize(items, min_sample=BUYER_MIN_SAMPLE)
    assert (summary["tenders"], summary["priced"], summary["at_budget"]) == (4, 3, 1)
    assert summary["discount_pct"]["median"] == 10.0
    assert summary["bids_median"] == 3
    # The market needs more: three prices are an anecdote there.
    thin = summarize(items)
    assert thin["discount_pct"] is None and thin["tenders"] == 4
    # A "discount" of 100% or more is no price.
    assert summarize([_awarded("1.0")] * 3, min_sample=3)["priced"] == 0


def test_examples_are_the_closest_in_size_newest_first():
    small, near, same, large = (_awarded("0.1", day=day) for day in (4, 3, 2, 1))
    budgets = {small.process_id: 2_000, near.process_id: 80_000, same.process_id: 100_000,
               large.process_id: 5_000_000}
    chosen = closest_in_size([small, near, same, large], Decimal("100000"), budgets, 2)
    assert chosen == [near, same]  # the two nearest, the newer first
    # Without a budget to compare: the newest.
    assert closest_in_size([large, small, near], None, budgets, 2) == [small, near]
