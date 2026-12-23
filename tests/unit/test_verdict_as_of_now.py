"""A stored verdict read on a later day: the short-deadline rule follows today's date."""

from datetime import datetime, timedelta, timezone

from services.product.verdict import CONSIDER, GO, GO_WITH_PARTNER, SKIP, as_of_now

NOW = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)


def test_a_go_with_days_left_stays_go():
    assert as_of_now(GO, "Πηγαίνετε.", NOW + timedelta(days=10), now=NOW) == (GO, "Πηγαίνετε.")


def test_a_go_with_little_time_left_becomes_consider_as_on_the_tender_page():
    verdict, headline = as_of_now(GO, "Πηγαίνετε.", datetime(2026, 12, 28, 13, 0, tzinfo=timezone.utc), now=NOW)
    assert verdict == CONSIDER
    assert headline == "Λίγος χρόνος για την προσφορά: η προθεσμία λήγει στις 28/12/2026."
    assert as_of_now(GO_WITH_PARTNER, "Με συνεργάτη.", NOW + timedelta(days=2), now=NOW)[0] == CONSIDER


def test_other_verdicts_passed_or_missing_deadlines_are_left_alone():
    assert as_of_now(SKIP, "Όχι.", NOW + timedelta(days=1), now=NOW) == (SKIP, "Όχι.")
    assert as_of_now(GO, "Πηγαίνετε.", NOW - timedelta(days=1), now=NOW) == (GO, "Πηγαίνετε.")
    assert as_of_now(GO, "Πηγαίνετε.", None, now=NOW) == (GO, "Πηγαίνετε.")
    assert as_of_now(None, None, NOW + timedelta(days=1), now=NOW) == (None, None)
    # A deadline stored without a time zone is read as UTC.
    assert as_of_now(GO, "Πηγαίνετε.", datetime(2026, 12, 26, 12, 0), now=NOW)[0] == CONSIDER
