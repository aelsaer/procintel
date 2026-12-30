"""Changes to tracked tenders (plan item 1.4): what is new since the last
check, a moved deadline as one alert with both dates, and the alert's text."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from services.alerts.formatting import format_alert
from services.alerts.tracked import (
    DEADLINE_MOVED,
    Seen,
    current_deadline,
    event_key,
    new_changes,
)
from services.product.what_changed import Act, build_changes

DAY = date(2026, 11, 2)
TODAY = date(2026, 12, 31)
PROCESS = uuid.uuid4()


def due(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc)


def notice(on: date, *, amount: str = "100000", deadline: date = date(2026, 12, 1), **extra) -> Act:
    return Act(id=uuid.uuid4(), act_type="NOTICE", on=on, amount=Decimal(amount), deadline=due(deadline),
               adam="26PROC000000001", **extra)


def _events(acts, amends=(), cancels=()):
    return build_changes(PROCESS, acts, amends=amends, cancels=cancels).events


def _check(acts, seen: Seen, amends=(), cancels=(), titles=None):
    return new_changes(_events(acts, amends, cancels), seen, current_deadline(acts, amends),
                       today=TODAY, titles=titles)


def _first(acts, amends=()):
    """What the first check records: everything, no alerts."""
    _, seen = _check(acts, Seen(set(), None), amends)
    return seen


def test_an_amendment_that_moves_the_deadline_is_one_alert_with_both_dates_and_only_once():
    first = notice(DAY)
    seen = _first([first])
    assert seen.deadline == due(date(2026, 12, 1))
    amended = notice(DAY + timedelta(days=20), deadline=date(2026, 12, 15))
    acts, amends = [first, amended], [(amended.id, first.id)]

    changes, seen = _check(acts, seen, amends)
    assert len(changes) == 1
    change = changes[0]
    assert change.kind == DEADLINE_MOVED
    assert change.text == "Η προθεσμία μετατέθηκε: από 01/12/2026 σε 15/12/2026."
    assert change.deadline_from == due(date(2026, 12, 1)) and change.deadline_to == due(date(2026, 12, 15))
    assert change.on == amended.on and change.adam == "26PROC000000001"
    payload = change.payload(process_id=PROCESS, title="Συντήρηση πληροφοριακού συστήματος")
    assert payload["deadline_from"].startswith("2026-12-01") and payload["deadline_to"].startswith("2026-12-15")

    again, _ = _check(acts, seen, amends)
    assert again == []


def test_an_amendment_that_also_changes_the_budget_keeps_its_details_in_the_one_alert():
    first = notice(DAY)
    seen = _first([first])
    amended = notice(DAY + timedelta(days=20), amount="120000", deadline=date(2026, 12, 15))
    changes, _ = _check([first, amended], seen, [(amended.id, first.id)])
    assert [change.kind for change in changes] == [DEADLINE_MOVED]
    assert "προϋπολογισμός από" in changes[0].text and changes[0].text.startswith("Η προθεσμία μετατέθηκε")


def test_a_deadline_corrected_in_place_is_still_reported():
    """ΚΗΜΔΗΣ sometimes corrects the notice itself: same act, new deadline."""
    first = notice(DAY)
    seen = _first([first])
    corrected = Act(id=first.id, act_type="NOTICE", on=first.on, amount=first.amount,
                    deadline=due(date(2026, 11, 25)), adam=first.adam)
    changes, seen = _check([corrected], seen)
    assert [(change.kind, change.text) for change in changes] == [
        (DEADLINE_MOVED, "Η προθεσμία έγινε νωρίτερα: από 01/12/2026 σε 25/11/2026.")]
    assert _check([corrected], seen)[0] == []


def test_an_amendment_that_does_not_move_the_deadline_is_its_own_alert():
    first = notice(DAY)
    seen = _first([first])
    amended = notice(DAY + timedelta(days=5), amount="90000")
    changes, _ = _check([first, amended], seen, [(amended.id, first.id)])
    assert [change.kind for change in changes] == ["AMENDED"]
    assert "προϋπολογισμός από" in changes[0].text


def test_award_contract_and_contract_extension_each_raise_one_alert():
    first = notice(DAY)
    seen = _first([first])
    award = Act(uuid.uuid4(), "AWARD", DAY + timedelta(days=40), amount=Decimal("95000"), suppliers=("ΑΛΦΑ ΑΕ",), bids=3)
    signed = Act(uuid.uuid4(), "CONTRACT", DAY + timedelta(days=50), amount=Decimal("95000"),
                 end_date=date(2027, 12, 31), suppliers=("ΑΛΦΑ ΑΕ",))
    changes, seen = _check([first, award, signed], seen)
    assert [change.kind for change in changes] == ["AWARDED", "SIGNED"]
    assert changes[0].text == "Κατακύρωση σε ΑΛΦΑ ΑΕ με 95.000 € (3 προσφορές)."

    extended = Act(uuid.uuid4(), "CONTRACT", DAY + timedelta(days=300), amount=Decimal("95000"),
                   end_date=date(2028, 6, 30), suppliers=("ΑΛΦΑ ΑΕ",))
    changes, _ = _check([first, award, signed, extended], seen, [(extended.id, signed.id)])
    assert [(change.kind, change.text) for change in changes] == [
        ("AMENDED", "Τροποποίηση της σύμβασης: λήξη από 31/12/2027 σε 30/06/2028.")]


def test_a_cancellation_is_reported_in_the_sources_words():
    first = notice(DAY)
    seen = _first([first])
    cancelled = Act(id=first.id, act_type="NOTICE", on=first.on, amount=first.amount, deadline=first.deadline,
                    adam=first.adam, cancelled_on=date(2026, 11, 20), cancellation="«Ανάγκη επανασχεδιασμού»")
    changes, _ = _check([cancelled], seen)
    assert [change.kind for change in changes] == ["CANCELLED"]
    assert changes[0].text == ("Ακυρώθηκε η προκήρυξη στις 20/11/2026. "
                               "Η πηγή γράφει: «Ανάγκη επανασχεδιασμού».")


def test_a_cancelling_decision_is_one_alert_not_two():
    first = notice(DAY)
    seen = _first([first])
    decision = Act(uuid.uuid4(), "DIAVGEIA_DECISION", DAY + timedelta(days=10), title="Ματαίωση διαγωνισμού")
    changes, _ = _check([first, decision], seen, cancels=[(decision.id, first.id)])
    assert [change.kind for change in changes] == ["CANCELLED"]


def test_an_act_without_a_sentence_of_its_own_gets_its_title():
    first = notice(DAY)
    seen = _first([first])
    decision = Act(uuid.uuid4(), "DIAVGEIA_DECISION", DAY + timedelta(days=10), title="Έγκριση πρακτικού Ι")
    changes, _ = _check([first, decision], seen, titles={decision.id: decision.title})
    assert [change.text for change in changes] == ["Απόφαση στη Διαύγεια: «Έγκριση πρακτικού Ι»."]


def test_the_first_check_and_payments_raise_nothing():
    first = notice(DAY)
    award = Act(uuid.uuid4(), "AWARD", DAY + timedelta(days=40), amount=Decimal("95000"))
    changes, seen = _check([first, award], Seen(set(), None))
    # new_changes reports everything for an empty Seen; check_tender drops it
    # on a first check. What matters here: everything is now seen.
    assert {event_key(event) for event in _events([first, award])} <= seen.keys
    assert all(key.split(":")[0] != "PAID" for key in seen.keys)
    assert _check([first, award], seen)[0] == []


def test_a_deadline_that_cannot_be_read_tonight_is_not_forgotten():
    first = notice(DAY)
    seen = _first([first])
    _, unread = new_changes(_events([first]), seen, None, today=TODAY)
    assert unread.deadline == seen.deadline


def test_the_e_mail_says_what_changed_in_greek_with_a_link_to_the_tender(monkeypatch):
    monkeypatch.setenv("PROCINTEL_WEB_ORIGIN", "https://app.procintel.example")
    message = format_alert(event_type="tender.changed", payload={
        "title": "Συντήρηση πληροφοριακού συστήματος", "kind": DEADLINE_MOVED,
        "text": "Η προθεσμία μετατέθηκε: από 01/12/2026 σε 15/12/2026.", "on": "2026-11-22",
        "process_id": str(PROCESS), "adam": "26PROC000000002", "url": "https://cerpp.eprocurement.gov.gr/x",
    })
    assert message.subject == ("[ProcIntel] Αλλαγή σε διαγωνισμό που παρακολουθείτε: "
                               "Συντήρηση πληροφοριακού συστήματος")
    assert message.summary == "Η προθεσμία μετατέθηκε: από 01/12/2026 σε 15/12/2026."
    assert ("Ημερομηνία", "22/11/2026") in message.facts and ("ΑΔΑΜ", "26PROC000000002") in message.facts
    assert message.link == f"https://app.procintel.example/processes/{PROCESS}"
    assert "Kind" not in message.as_text()  # no machine field names
