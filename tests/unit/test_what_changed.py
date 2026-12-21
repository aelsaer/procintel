"""What changed on a tender and around it: facts with dates, never a cause."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from services.product.verdict import NO_CHANGES, TenderFacts, decide
from services.product.what_changed import (
    AROUND,
    TENDER,
    Act,
    Payments,
    Similar,
    build_changes,
    chains,
    source_words,
)

DAY = date(2026, 3, 2)
# Words that would claim a cause. The view states what happened, not why.
CAUSAL = ("επειδή", "λόγω", "εξαιτίας", "γι' αυτό", "οπότε", "αιτία", "because")


def deadline(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc)


def notice(on: date, *, amount: str = "100000", due: date | None = None, **extra) -> Act:
    return Act(id=uuid.uuid4(), act_type="NOTICE", on=on, amount=Decimal(amount),
               deadline=deadline(due or on + timedelta(days=30)), adam=f"26PROC{on:%m%d}", **extra)


def test_amendments_are_ordered_by_the_links_even_on_the_same_day() -> None:
    first, second, third = (notice(DAY) for _ in range(3))
    # third amends second, second amends first; all published the same day.
    ordered = chains([third, first, second], [(third.id, second.id), (second.id, first.id)])
    assert [[act.id for act in chain] for chain in ordered] == [[first.id, second.id, third.id]]


def test_deadline_and_budget_changes_are_stated_from_first_to_last() -> None:
    first = notice(DAY, due=date(2026, 4, 1))
    second = notice(DAY + timedelta(days=10), due=date(2026, 4, 15))
    third = notice(DAY + timedelta(days=20), amount="120000", due=date(2026, 4, 29))
    result = build_changes(uuid.uuid4(), [first, second, third],
                           amends=[(second.id, first.id), (third.id, second.id)])
    assert ("Η προθεσμία μετατέθηκε με τροποποίηση: από 01/04/2026 σε 29/04/2026 "
            "(η προκήρυξη άλλαξε 2 φορές).") in result.changes
    assert "Ο προϋπολογισμός άλλαξε με τροποποίηση: από 100.000 € σε 120.000 € (+20%)." in result.changes
    amended = [event for event in result.events if event.kind == "AMENDED"]
    assert [event.on for event in amended] == [second.on, third.on]
    assert amended[0].text == "Τροποποίηση της προκήρυξης: προθεσμία από 01/04/2026 σε 15/04/2026."
    assert amended[0].url and second.adam in amended[0].url
    assert [event.kind for event in result.events].count("PUBLISHED") == 1


def test_an_amendment_that_changes_no_published_field_says_so() -> None:
    first = notice(DAY)
    second = notice(DAY + timedelta(days=3), due=DAY + timedelta(days=30))
    result = build_changes(uuid.uuid4(), [first, second], amends=[(second.id, first.id)])
    assert result.changes == ["Η προκήρυξη τροποποιήθηκε 1 φορά, χωρίς αλλαγή σε προθεσμία ή προϋπολογισμό "
                              "στα δημοσιευμένα πεδία."]


def test_a_cancellation_quotes_the_source_and_adds_nothing() -> None:
    words = source_words("Ακύρωση λόγω λανθασμένης καταχώρησης", "Λανθασμένο αρχείο")
    assert words == "«Ακύρωση λόγω λανθασμένης καταχώρησης» – «Λανθασμένο αρχείο»"
    assert source_words("Ίδιο", "ίδιο") == "«Ίδιο»"
    assert source_words(None, "  ") is None
    act = notice(DAY, cancelled_on=DAY + timedelta(days=5), cancellation=words)
    result = build_changes(uuid.uuid4(), [act])
    assert result.changes[0] == f"Ακυρώθηκε η προκήρυξη στις 07/03/2026. Η πηγή γράφει: {words}."
    cancelled = next(event for event in result.events if event.kind == "CANCELLED")
    assert cancelled.on == DAY + timedelta(days=5)


def test_contract_changes_and_payments_against_the_latest_value() -> None:
    signed = Act(uuid.uuid4(), "CONTRACT", DAY, amount=Decimal("50000"), end_date=date(2026, 12, 31),
                 suppliers=("ΑΛΦΑ ΑΕ",))
    amended = Act(uuid.uuid4(), "CONTRACT", DAY + timedelta(days=200), amount=Decimal("60000"),
                  end_date=date(2027, 6, 30), suppliers=("ΑΛΦΑ ΑΕ",))
    paid = Payments(count=3, total=Decimal("30000"), first_on=DAY + timedelta(days=40),
                    last_on=DAY + timedelta(days=220))
    result = build_changes(uuid.uuid4(), [signed, amended], amends=[(amended.id, signed.id)], payments=paid)
    assert ("Η σύμβαση τροποποιήθηκε 1 φορά: αξία από 50.000 € σε 60.000 €, λήξη από 31/12/2026 "
            "σε 30/06/2027.") in result.changes
    assert result.events[0].text == "Υπογράφηκε σύμβαση με ΑΛΦΑ ΑΕ: 50.000 €, λήξη 31/12/2026."
    assert result.events[-1].text == "Πληρωμές ως εδώ: 30.000 € σε 3 πληρωμές (50% της αξίας της σύμβασης)."


def test_similar_purchases_are_shown_around_it_with_the_last_one_compared() -> None:
    target = notice(DAY, amount="120000")
    earlier = [
        Similar(uuid.uuid4(), "Συντήρηση συστήματος 2025", date(2025, 3, 1), False, Decimal("100000"),
                Decimal("90000"), ("ΒΗΤΑ ΑΕ",)),
        Similar(uuid.uuid4(), "Συντήρηση συστήματος 2024", date(2024, 3, 1), True, Decimal("95000"), None),
    ]
    result = build_changes(uuid.uuid4(), [target], similar=earlier)
    assert result.changes == [
        "Την προηγούμενη φορά που ο φορέας αγόρασε κάτι παρόμοιο (03/2025, «Συντήρηση συστήματος 2025»): "
        "την πήρε ΒΗΤΑ ΑΕ με 90.000 €. Ο προϋπολογισμός ήταν 100.000 €· τώρα 120.000 € (+20%).",
        "Τα τελευταία 3 χρόνια ο φορέας έκανε 2 παρόμοιες αγορές· ακυρώθηκε η 1.",
    ]
    around = [event for event in result.events if event.scope == AROUND]
    assert [event.kind for event in around] == ["SIMILAR", "SIMILAR"]
    assert around[0].on == date(2024, 3, 1) and "ακυρώθηκε" in around[0].text
    assert around[1].process_id == str(earlier[0].process_id)
    assert all(event.scope == TENDER for event in result.events if event.kind == "PUBLISHED")


def test_no_sentence_claims_a_cause() -> None:
    first = notice(DAY, due=date(2026, 4, 1))
    second = notice(DAY + timedelta(days=9), amount="90000", due=date(2026, 3, 20))
    result = build_changes(
        uuid.uuid4(), [first, second], amends=[(second.id, first.id)],
        similar=[Similar(uuid.uuid4(), "Παρόμοιο", date(2025, 1, 1), True, Decimal("80000"), None)],
    )
    assert any("έγινε νωρίτερα" in change for change in result.changes)
    for text in [*result.changes, *(event.text for event in result.events)]:
        assert not any(word in text.casefold() for word in CAUSAL), text


def test_the_verdict_answers_what_changed_only_when_it_was_looked_up() -> None:
    now = datetime(2026, 3, 10, tzinfo=timezone.utc)
    base = dict(now=now, deadline=now + timedelta(days=20), announced=True, budget=Decimal("50000"),
                field_match=True)
    keys = [answer.key for answer in decide(TenderFacts(**base), None).answers]
    assert "changed" not in keys
    nothing = decide(TenderFacts(**base, changes=()), None)
    answer = next(answer for answer in nothing.answers if answer.key == "changed")
    assert (answer.question, answer.answer, answer.tone) == ("Τι άλλαξε;", NO_CHANGES, "UNKNOWN")
    changes = tuple(f"Αλλαγή {n}." for n in range(5))
    answer = next(a for a in decide(TenderFacts(**base, changes=changes), None).answers if a.key == "changed")
    assert answer.answer == "Αλλαγή 0. Αλλαγή 1. Αλλαγή 2. Και 2 ακόμη στην ενότητα «Τι άλλαξε»."
    assert answer.tone == "INFO"


def test_a_deadline_moved_within_the_same_day_is_not_a_change() -> None:
    first = notice(DAY, due=date(2026, 6, 11))
    second = Act(uuid.uuid4(), "NOTICE", DAY + timedelta(days=3), amount=first.amount,
                 deadline=first.deadline + timedelta(hours=3), adam="26PROC2")
    result = build_changes(uuid.uuid4(), [first, second], amends=[(second.id, first.id)])
    assert result.changes == ["Η προκήρυξη τροποποιήθηκε 1 φορά, χωρίς αλλαγή σε προθεσμία ή προϋπολογισμό "
                              "στα δημοσιευμένα πεδία."]


def test_a_deadline_moved_and_moved_back_says_so() -> None:
    first = notice(DAY, due=date(2026, 6, 4))
    second = notice(DAY + timedelta(days=2), due=date(2026, 6, 11))
    third = notice(DAY + timedelta(days=4), due=date(2026, 6, 4))
    result = build_changes(uuid.uuid4(), [first, second, third], amends=[(second.id, first.id), (third.id, second.id)])
    assert result.changes[0] == ("Η προθεσμία άλλαξε με τροποποιήσεις και είναι ξανά 04/06/2026 "
                                 "(η προκήρυξη άλλαξε 2 φορές).")
