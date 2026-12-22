"""Relationship traces and their measurement: the pure parts."""

from __future__ import annotations

import random
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest

from services.analytics.backtests.relationship_traces import (
    Record,
    auc,
    fit_logistic,
    predict,
    report,
    trace_as_rule,
)
from services.analytics.relationship_traces import (
    CANCEL_SETTLE_DAYS,
    BuyerProcess,
    SupplierTotals,
    build_traces,
    split_run_awards,
)

AS_OF = date(2026, 6, 1)
SINCE = date(2025, 6, 1)
OPEN = "Ανοιχτή διαδικασία"
DIRECT = "Απευθείας ανάθεση"


def _process(supplier=None, *, days_before=30, cpv4="7226", procedure=OPEN, **extra) -> BuyerProcess:
    awarded = AS_OF - timedelta(days=days_before)
    return BuyerProcess(
        process_id=uuid.uuid4(), cpv4=cpv4, procedure_type=procedure,
        supplier_ids=(supplier,) if supplier else (), awarded_on=awarded if supplier else None,
        notice_on=extra.pop("notice_on", awarded - timedelta(days=40)), **extra,
    )


def test_split_runs_count_small_awards_that_add_up_above_the_threshold():
    t = Decimal("30000")
    day = date(2026, 1, 1)
    # Three within 90 days adding up to 45k: a run. One alone: not.
    awards = [(day, Decimal("15000")), (day + timedelta(days=40), Decimal("15000")),
              (day + timedelta(days=120), Decimal("15000")), (day + timedelta(days=400), Decimal("29000"))]
    assert split_run_awards(awards, threshold=t) == 3
    # Two close together under the threshold in total: not a run.
    assert split_run_awards([(day, Decimal("5000")), (day + timedelta(days=10), Decimal("5000"))], threshold=t) == 0
    assert split_run_awards([], threshold=t) == 0


def test_traces_count_only_what_was_known_before_the_date():
    usual, other = uuid.uuid4(), uuid.uuid4()
    amended_id = uuid.uuid4()
    rows = [
        # The usual supplier's tenders with the buyer, one of them amended up.
        BuyerProcess(process_id=amended_id, cpv4="7226", procedure_type=OPEN, supplier_ids=(usual,),
                     awarded_on=AS_OF - timedelta(days=200), notice_on=AS_OF - timedelta(days=250),
                     max_bids=1, has_contract=True),
        _process(usual, days_before=150, max_bids=1, has_contract=True),
        _process(usual, days_before=100, max_bids=3, has_contract=True),
        _process(usual, days_before=50, max_bids=1),
        _process(other, days_before=60, max_bids=2, has_contract=True),
        # Small direct awards to the usual supplier, close together: a run.
        _process(usual, days_before=80, procedure=DIRECT, value_net=Decimal("20000")),
        _process(usual, days_before=40, procedure=DIRECT, value_net=Decimal("20000")),
        _process(other, days_before=20, procedure=DIRECT, value_net=Decimal("5000")),
        # Another field: counts for the buyer, not for the field.
        _process(other, days_before=70, cpv4="4500", max_bids=1),
        # Awarded on the day or later: not known yet.
        _process(other, days_before=0, max_bids=1),
        _process(other, days_before=-30, max_bids=1),
        # Cancelled tenders: one the usual supplier later won the field after,
        # one too recent to have been recorded as cancelled.
        _process(None, notice_on=AS_OF - timedelta(days=180), cancellation_known=True, cancelled=True),
        _process(None, notice_on=AS_OF - timedelta(days=CANCEL_SETTLE_DAYS - 5), cancellation_known=True,
                 cancelled=True),
        _process(None, notice_on=AS_OF - timedelta(days=170), cancellation_known=True),
    ]
    totals = SupplierTotals(awards=10, awards_here=6, class_awards=8, class_awards_here=4, class_buyers=3, buyers=4)
    traces = build_traces(rows, supplier_id=usual, cpv4="7226", since=SINCE, as_of=AS_OF, supplier=totals,
                          amended_up=frozenset({amended_id}))
    assert traces.buyer_awards == 9
    assert traces.buyer_class_awards == 8
    assert (traces.single_bid, traces.competitive_with_bids) == (4, 6)
    assert (traces.direct_to_supplier, traces.direct_awards) == (2, 3)
    assert (traces.amended_up, traces.contracts) == (1, 4)
    assert (traces.supplier_amended_up_here, traces.supplier_contracts_here) == (1, 3)
    assert traces.split_awards == 2
    assert (traces.cancelled, traces.tenders_cancel_known) == (1, 2)
    assert traces.cancelled_before_supplier_win == 1
    features = traces.features()
    assert features["supplier_dependency_pct"] == 60.0
    assert features["buyer_share_pct"] == 75.0  # 6 of 8 in the field (4 tenders + 2 direct awards)
    assert features["home_pct"] == 50.0
    assert features["single_bid_pct"] == pytest.approx(66.7)
    assert features["direct_to_supplier_pct"] == pytest.approx(66.7)
    assert features["supplier_amended_up_pct"] == pytest.approx(33.3)
    # Too few contracts and tenders for a buyer-wide share.
    assert features["amended_up_pct"] is None and features["cancelled_pct"] is None


def test_traces_without_a_usual_supplier_keep_only_the_buyer_ones():
    rows = [_process(uuid.uuid4(), days_before=10 * i, max_bids=1) for i in range(1, 7)]
    features = build_traces(rows, supplier_id=None, cpv4="7226", since=SINCE, as_of=AS_OF).features()
    assert features["single_bid_pct"] == 100.0
    assert all(features[name] is None for name in (
        "supplier_dependency_pct", "buyer_share_pct", "home_pct", "direct_to_supplier_pct", "split_awards",
    ))


def test_auc():
    assert auc([1, 2, 3, 4], [False, False, True, True]) == 1.0
    assert auc([1, 2, 3, 4], [True, True, False, False]) == 0.0
    assert auc([1, 1, 1, 1], [True, False, True, False]) == 0.5
    assert auc([1, 2], [True, True]) is None


def test_logistic_regression_finds_the_direction():
    rng = random.Random(7)
    rows, labels = [], []
    for _ in range(400):
        x = rng.uniform(-2, 2)
        rows.append([x])
        labels.append(rng.random() < 1 / (1 + pow(2.718281828, -2 * x)))
    weights = fit_logistic(rows, labels, l2=0.1)
    assert weights[1] == pytest.approx(2, abs=0.6)
    assert predict(weights, [2.0]) > 0.9 > 0.1 > predict(weights, [-2.0])


def _records(n: int, *, seed: int = 3) -> list[Record]:
    """The score says nothing; a trace of 70 or more means the known supplier wins."""
    rng = random.Random(seed)
    records = []
    for i in range(n):
        trace = rng.uniform(0, 100)
        score = rng.uniform(0, 100)
        newcomer = rng.random() < (0.01 if trace >= 70 else 0.5)
        records.append(Record(
            process_id=str(uuid.UUID(int=i)), procedures="COMPETITIVE", is_check=i % 2 == 1, history_months=12,
            verdict="GO", rule="GOOD_ODDS", score=score, newcomer_won=newcomer, incumbent_known=True,
            incumbent_kept=not newcomer, features={"buyer_share_pct": trace},
        ))
    return records


def test_a_trace_that_predicts_the_known_supplier_becomes_a_rule_and_beats_the_score():
    records = _records(1200)
    fit = [r for r in records if not r.is_check]
    check = [r for r in records if r.is_check]
    rule = trace_as_rule(fit, check, "buyer_share_pct", high=True)
    assert rule is not None and rule["when"].startswith(">=")
    assert rule["check"]["flagged"] > 100 and rule["check"]["newcomer_won_pct"] < 8
    found = report(records)["COMPETITIVE"]
    trace = found["traces"]["buyer_share_pct"]
    assert trace["auc_alone"] > 0.65 > found["score"]["auc"]
    assert trace["with_score"]["auc_gain"] > 0.1
    assert found["traces"]["home_pct"]["coverage_pct"] == 0.0
    assert found["traces"]["home_pct"]["as_rule"] is None


def test_a_trace_with_nothing_to_say_finds_no_rule():
    rng = random.Random(5)
    records = [
        Record(process_id=str(uuid.UUID(int=i)), procedures="DIRECT", is_check=i % 2 == 1, history_months=12,
               verdict="GO", rule="GOOD_ODDS", score=50.0, newcomer_won=rng.random() < 0.3, incumbent_known=False,
               incumbent_kept=False, features={"cancelled_pct": rng.uniform(0, 100)})
        for i in range(600)
    ]
    found = report(records)["DIRECT"]["traces"]["cancelled_pct"]
    assert found["as_rule"] is None
    assert 0.4 < found["auc_alone"] < 0.6
