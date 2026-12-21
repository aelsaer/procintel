"""Does the buyer pay, and do its contracts finish: a range, never a guess."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

from services.analytics.payment_record import (
    Contract,
    Payment,
    PaymentRecord,
    Range,
    _contract,
    add,
    describe,
    measure,
)
from services.product.verdict import TenderFacts, decide

TODAY = date(2026, 12, 20)
ALPHA, BETA = "alpha", "beta"


def contract(signed: date, value: str = "10000", *, ends: date | None = None, supplier: str = ALPHA,
             first_value: str | None = None, first_ends: date | None = None, amendments: int = 0,
             terminated: bool = False) -> Contract:
    return Contract(
        id=uuid.uuid4(), process_id=uuid.uuid4(), signed_on=signed, value=Decimal(value),
        first_value=Decimal(first_value or value), ends=ends, first_ends=first_ends or ends,
        suppliers=frozenset({supplier}), amendments=amendments, terminated=terminated,
    )


def paid(of: Contract, on: date, amount: str = "10000") -> Payment:
    return Payment(on, Decimal(amount), of.process_id)


def loose(on: date, amount: str = "10000", supplier: str = ALPHA) -> Payment:
    return Payment(on, Decimal(amount), None, frozenset({supplier}))


def test_paid_in_time_counts_linked_payments_low_and_same_supplier_payments_high() -> None:
    linked_one = contract(date(2026, 2, 1))
    loose_one = contract(date(2026, 3, 1))
    other_supplier = contract(date(2026, 4, 1))
    too_late = contract(date(2026, 5, 1))
    too_recent = contract(date(2026, 10, 1))         # signed under 120 days ago: not measured
    before_payments = contract(date(2025, 11, 1))    # before payments were published: not measured
    record = measure(
        [linked_one, loose_one, other_supplier, too_late, too_recent, before_payments],
        [paid(linked_one, date(2026, 3, 1)), paid(too_late, date(2026, 9, 1)), paid(too_recent, date(2026, 10, 5))],
        [loose(date(2026, 3, 20)), loose(date(2026, 4, 10), supplier=BETA)],
        today=TODAY, min_contracts=1,
    )
    assert record.paid_in_time == Range(low_n=1, high_n=2, sample=4)
    assert record.paid_in_time.text() == "25–50%"
    assert record.contracts == 6


def test_paid_in_full_needs_ninety_percent_of_the_latest_value() -> None:
    full = contract(date(2026, 1, 10), "10000", ends=date(2026, 6, 30))
    partly = contract(date(2026, 1, 20), "10000", ends=date(2026, 6, 30))
    raised = contract(date(2026, 2, 1), "12000", ends=date(2026, 7, 31), first_value="10000",
                      first_ends=date(2026, 5, 31), amendments=1)
    running = contract(date(2026, 2, 1), "10000", ends=date(2026, 11, 30))   # ended under 90 days ago
    record = measure(
        [full, partly, raised, running],
        [paid(full, date(2026, 7, 1), "9000"), paid(partly, date(2026, 7, 1), "5000"),
         paid(raised, date(2026, 8, 1), "10000")],
        # 4,000 to the same supplier, not linked: enough for `partly`, and for `raised` too (14,000 of 12,000).
        [loose(date(2026, 7, 15), "4000")],
        today=TODAY, min_contracts=1,
    )
    assert record.paid_in_full == Range(low_n=1, high_n=3, sample=3)
    assert (record.amended, record.extended, record.raised) == (1, 1, 1)


def test_terminations_count_and_data_corrections_are_left_out() -> None:
    row = dict(id=uuid.uuid4(), process_id=uuid.uuid4(), signed_on=date(2026, 2, 1), amount_net=Decimal("1000"),
               end_date=None, suppliers=[ALPHA], latest_value=None, latest_ends=None, amendments=0,
               ended_by_source=False)
    assert _contract(SimpleNamespace(**row, cancelled=True,
                                     cancellation_type="Ακύρωση λόγω λανθασμένης καταχώρησης")) is None
    ended = _contract(SimpleNamespace(**row, cancelled=True, cancellation_type="Λύση Σύμβασης"))
    assert ended is not None and ended.terminated
    amended_to_end = _contract(SimpleNamespace(**{**row, "ended_by_source": True}, cancelled=False,
                                               cancellation_type=None))
    assert amended_to_end.terminated


def test_a_buyer_below_the_minimum_gets_no_figure() -> None:
    record = measure([contract(date(2026, 2, 1))], [], [], today=TODAY)
    assert record.paid_in_time is None and record.paid_in_full is None


COUNTRY = PaymentRecord(paid_in_time=Range(300, 530, 1000), paid_in_full=Range(510, 600, 1000),
                        contracts=100000, amended=8000, extended=5000, raised=2000, terminated=300)


def test_describe_compares_with_the_country_and_states_the_range() -> None:
    slow = PaymentRecord(paid_in_time=Range(10, 20, 100), paid_in_full=None, contracts=150, amended=0,
                         extended=0, raised=0, terminated=0)
    notes, tone = describe(slow, COUNTRY)
    assert notes[0] == ("Πρώτη πληρωμή μέσα σε 90 ημέρες από την υπογραφή: 10–20% των συμβάσεών του "
                        "(100 συμβάσεις από τον Ιανουάριο 2026· σε όλη τη χώρα 30–53%).")
    assert notes[1].startswith("Το εύρος: από τις πληρωμές που η πηγή συνδέει με τη σύμβαση")
    assert tone == "WARN"
    fast = PaymentRecord(paid_in_time=Range(60, 65, 100), paid_in_full=None, contracts=150, amended=0,
                         extended=0, raised=0, terminated=0)
    assert describe(fast, COUNTRY)[1] == "GOOD"
    middle = PaymentRecord(paid_in_time=Range(40, 50, 100), paid_in_full=None, contracts=150, amended=0,
                           extended=0, raised=0, terminated=0)
    assert describe(middle, COUNTRY)[1] == "UNKNOWN"


def test_a_range_too_wide_says_nothing_and_does_not_set_the_tone() -> None:
    unlinked = PaymentRecord(paid_in_time=Range(1, 88, 100), paid_in_full=None, contracts=150, amended=0,
                             extended=0, raised=0, terminated=0)
    notes, tone = describe(unlinked, COUNTRY)
    assert notes == ["Πρώτη πληρωμή μέσα σε 90 ημέρες από την υπογραφή: δεν φαίνεται καθαρά, γιατί η πηγή "
                     "σπάνια συνδέει τις πληρωμές του με σύμβαση (από 1–88%, 100 συμβάσεις)."]
    assert tone == "UNKNOWN"


def test_terminations_warn_by_rate_not_by_count() -> None:
    big = PaymentRecord(paid_in_time=None, paid_in_full=None, contracts=23003, amended=951, extended=246,
                        raised=69, terminated=129)
    notes, tone = describe(big, COUNTRY)
    assert notes[-1] == ("Η πηγή καταγράφει «Λύση Σύμβασης» σε 129 από τις 23.003 συμβάσεις του από τον "
                         "Ιούλιο 2025 (0,6%· σε όλη τη χώρα 0,3%).")
    assert notes[0] == ("Τροποποίησε 951 από τις 23.003 συμβάσεις του από τον Ιούλιο 2025 "
                        "(παράταση σε 246, αύξηση αξίας σε 69).")
    assert tone == "UNKNOWN"
    small = PaymentRecord(paid_in_time=None, paid_in_full=None, contracts=40, amended=0, extended=0, raised=0,
                          terminated=3)
    assert describe(small, COUNTRY)[1] == "WARN"


def test_the_country_is_the_sum_of_the_buyers() -> None:
    one = PaymentRecord(Range(1, 2, 4), None, 6, 1, 1, 0, 0)
    two = PaymentRecord(Range(3, 3, 6), Range(1, 2, 3), 10, 2, 0, 1, 1)
    assert add([one, two]) == PaymentRecord(Range(4, 5, 10), Range(1, 2, 3), 16, 3, 1, 1, 1)


def test_the_buyer_answer_uses_the_record_instead_of_the_median_delay() -> None:
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    base = dict(now=now, deadline=now + timedelta(days=20), announced=True, budget=Decimal("50000"),
                field_match=True, country_payments=COUNTRY)
    record = PaymentRecord(paid_in_time=Range(10, 20, 100), paid_in_full=None, contracts=150, amended=0,
                           extended=0, raised=0, terminated=0)
    answer = next(a for a in decide(TenderFacts(**base, payment_record=record), None).answers if a.key == "buyer")
    assert answer.answer.startswith("Πρώτη πληρωμή μέσα σε 90 ημέρες")
    assert "Πληρώνει συνήθως" not in answer.answer and "Δεν ξέρουμε ακόμη" not in answer.answer
    assert answer.tone == "WARN"
    empty = PaymentRecord(None, None, 3, 0, 0, 0, 0)
    answer = next(a for a in decide(TenderFacts(**base, payment_record=empty), None).answers if a.key == "buyer")
    assert answer.answer == "Δεν υπάρχουν αρκετά στοιχεία για πληρωμές, ακυρώσεις ή αναδόχους."
