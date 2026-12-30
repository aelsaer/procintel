"""Experience and staff terms: the owner confirms once which projects and
people cover a term; the same term, and later terms in the same words, are
settled by that answer while the count, the period, the amount and the
years of experience still hold. Nothing here makes a term "not met"."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from services.product.experience import requirement, subject
from services.product.fact_check import Budget, Context, check_term
from services.product.qualification import matrix, term_key

DEADLINE = date(2027, 1, 15)
DOC = str(uuid4())
SCOPE = ("@CPV:72260000", "@BUYER:b1")


def reference(seq, title, *, done="2025-06-30", amount=300_000, share=None, value="Δήμος · σύμβαση"):
    return dict(seq=seq, category="REFERENCE", title=title, value=value, amount_eur=None if amount is None
                else str(amount), completed_on=done, share_pct=None if share is None else str(share),
                valid_from="2023-01-01", expires=None, valid=True, register=True, role="ανάδοχος")


def person(seq, title, years, *, valid=True, value="ΠΕ Πληροφορικής"):
    return dict(seq=seq, category="STAFF", title=title, value=value, experience_years=years, valid=valid,
                valid_from="2020-01-01", expires=None, register=True, role=None)


ERP_1 = reference(101, "ERP για τον Δήμο Α", value="Οικονομική διαχείριση ΟΤΑ, ERP")
ERP_2 = reference(102, "ERP για τον Δήμο Β", done="2024-03-01", amount=150_000)
OLD = reference(103, "Πύλη δεδομένων", done="2022-05-01")
MANAGER = person(201, "Υπεύθυνος έργου Α", 12)
JUNIOR = person(202, "Υπεύθυνος έργου Β", 3)

ERP_TERM = ("Να έχει ολοκληρώσει την τελευταία τριετία δύο (2) συμβάσεις για ERP σύστημα οικονομικής "
            "διαχείρισης σε ΟΤΑ.")


def term(kind, text, *, threshold=None, doc=DOC, **extra):
    return dict(kind=kind, title=text[:60], description=text, threshold=threshold, source="AI_READING",
                requirement_type="TECHNICAL", evidence_document_id=doc, evidence_page=3, source_excerpt=text,
                mandatory=True, status="UNREVIEWED", id="ai-0", **extra)


def keyed(item):
    return dict(item, term=term_key(item))


def match(item, facts, *, seq=900, confirmed_at="2026-11-02T10:00:00+00:00", scope=SCOPE):
    return dict(seq=seq, kind=item["kind"], subject=sorted(subject(item, scope)), facts=list(facts),
                term_key=term_key(item), process_id="p0", confirmed_at=confirmed_at)


def context(*facts, matches=(), budget=None, scope=SCOPE, horizon=DEADLINE):
    return Context(facts=list(facts), horizon=horizon, matches=list(matches), budget=budget, scope=scope)


# --- reading the term ---------------------------------------------------------------

def test_the_subject_leaves_out_what_is_checked_again():
    two = subject(term("EXPERIENCE", ERP_TERM))
    three = subject(term("EXPERIENCE", ERP_TERM.replace("δύο (2)", "τρεις (3)").replace("τριετία", "πενταετία")
                         + " Αξίας τουλάχιστον 100.000 €."))
    assert two == three and {"ERP", "ΟΤΑ"} <= two
    # A figure that is not checked stays a word: 500 users is not 300 users.
    assert subject(term("EXPERIENCE", "Έργο ERP για 500 χρήστες.")) != subject(
        term("EXPERIENCE", "Έργο ERP για 300 χρήστες."))


def test_the_strictest_reading_of_count_and_period():
    need = requirement(term("EXPERIENCE", ERP_TERM), context())
    assert (need.count, need.since) == (2, date(2024, 1, 15))
    assert requirement(term("EXPERIENCE", "Την τελευταία πενταετία 1 έως 3 έργα."), context()).count == 3
    assert requirement(term("EXPERIENCE", "Την τελευταία πενταετία ένα έργο."), context()).since == date(2022, 1, 15)
    assert requirement(term("EXPERIENCE", "Από 1.1.2025 έως τη δημοσίευση ένα έργο."), context()).since == \
        date(2025, 1, 1)
    # No period stated: the last three years, as the law sets for services and supplies.
    assert requirement(term("EXPERIENCE", "Ένα συναφές έργο."), context()).since == date(2024, 1, 15)
    # "Τα τελευταία 3 έτη" is a period, not a count of three projects.
    assert requirement(term("EXPERIENCE", "Τα τελευταία 3 έτη τουλάχιστον δύο συμβάσεις."), context()).count == 2


# --- before any answer ---------------------------------------------------------------

def test_without_an_answer_the_term_stays_open_with_the_closest_facts():
    found = check_term(keyed(term("EXPERIENCE", ERP_TERM)), context(ERP_1, OLD, MANAGER))
    assert found.status == "UNREVIEWED" and "ισχύει και σε άλλους διαγωνισμούς" in found.reason
    # Projects first, the one whose words match first of all; staff only when its words match.
    assert found.candidates[0] == 101 and 103 in found.candidates and 201 not in found.candidates
    staff = check_term(keyed(term("STAFF", "Υπεύθυνος έργου με 10 έτη εμπειρίας.")), context(ERP_1, MANAGER))
    assert staff.candidates[0] == 201


# --- the owner's answer ----------------------------------------------------------------

def test_the_answer_settles_the_same_term_while_its_facts_hold():
    item = keyed(term("EXPERIENCE", ERP_TERM))
    answered = match(item, [101, 102])
    found = check_term(item, context(ERP_1, ERP_2, matches=[answered]))
    assert (found.status, found.facts, found.match) == ("MET", (101, 102), 900)
    # A fact retired or out of force since: choose again.
    lapsed = check_term(item, context(ERP_1, matches=[answered]))
    assert lapsed.status == "UNREVIEWED" and "#102" in lapsed.reason


def test_a_later_term_in_the_same_words_reuses_the_answer_with_the_figures_checked_again():
    first = term("EXPERIENCE", ERP_TERM)
    answered = match(first, [101, 102])
    later = keyed(term("EXPERIENCE", ERP_TERM, doc=str(uuid4())))
    found = check_term(later, context(ERP_1, ERP_2, matches=[answered]))
    assert (found.status, found.match) == ("MET", 900) and "επιβεβαιώσατε στις 02/11/2026" in found.reason
    # Three projects asked: the two confirmed are not enough.
    more = keyed(term("EXPERIENCE", ERP_TERM.replace("δύο (2)", "τρεις (3)"), doc=str(uuid4())))
    short = check_term(more, context(ERP_1, ERP_2, matches=[answered]))
    assert short.status == "UNREVIEWED" and "Ζητούνται 3 έργα" in short.reason
    # A later deadline moves the period: the project of March 2024 falls out.
    moved = check_term(later, context(ERP_1, ERP_2, matches=[answered], horizon=date(2027, 6, 30)))
    assert moved.status == "UNREVIEWED" and "01/03/2024" in moved.reason


def test_the_amount_is_checked_against_the_projects():
    first = term("EXPERIENCE", ERP_TERM)
    answered = match(first, [101, 102])
    each = keyed(term("EXPERIENCE", ERP_TERM + " Αξίας τουλάχιστον 200.000 € η καθεμία.", doc=str(uuid4())))
    pages = {(each["evidence_document_id"], 3): frozenset({Decimal(200000)})}
    found = check_term(each, Context(facts=[ERP_1, ERP_2], horizon=DEADLINE, matches=[answered], scope=SCOPE,
                                     page_numbers=pages))
    assert found.status == "UNREVIEWED" and "200.000 € το καθένα" in found.reason
    total = keyed(term("EXPERIENCE", ERP_TERM + " Συνολικής αξίας τουλάχιστον 400.000 €.", doc=str(uuid4())))
    pages = {(total["evidence_document_id"], 3): frozenset({Decimal(400000)})}
    assert check_term(total, Context(facts=[ERP_1, ERP_2], horizon=DEADLINE, matches=[answered], scope=SCOPE,
                                     page_numbers=pages)).status == "MET"
    # A share of the contract value is worked out from the notice: 150% of 300.000 € = 450.000 €.
    share = keyed(term("EXPERIENCE", ERP_TERM + " Αθροιστικής αξίας 150% της εκτιμώμενης αξίας.", doc=str(uuid4())))
    assert check_term(share, context(ERP_1, ERP_2, matches=[answered],
                                     budget=Budget(net=Decimal(300_000)))).status == "MET"
    # The company's part of a joint contract counts, not the whole.
    half = dict(ERP_1, share_pct="50")
    assert check_term(share, context(half, ERP_2, matches=[answered],
                                     budget=Budget(net=Decimal(300_000)))).status == "UNREVIEWED"


def test_other_words_are_not_reused_but_preselect_the_closest_answer():
    answered = match(term("EXPERIENCE", ERP_TERM), [101, 102])
    other = keyed(term("EXPERIENCE", ERP_TERM.replace("σε ΟΤΑ", "σε ΟΤΑ και νοσοκομεία με 300 χρήστες"),
                       doc=str(uuid4())))
    found = check_term(other, context(ERP_1, ERP_2, OLD, matches=[answered]))
    assert found.status == "UNREVIEWED" and found.preselected == (101, 102)


def test_a_term_about_this_tenders_object_is_reused_only_for_the_same_buyer_and_cpv():
    related = "Δύο (2) συμβάσεις συναφείς με το αντικείμενο της παρούσας."
    answered = match(term("EXPERIENCE", related), [101, 102])
    again = keyed(term("EXPERIENCE", related, doc=str(uuid4())))
    assert check_term(again, context(ERP_1, ERP_2, matches=[answered])).status == "MET"
    elsewhere = context(ERP_1, ERP_2, matches=[answered], scope=("@CPV:79340000", "@BUYER:b2"))
    assert check_term(again, elsewhere).status == "UNREVIEWED"


def test_staff_years_are_checked_again():
    first = term("STAFF", "Υπεύθυνος έργου με τουλάχιστον 10 έτη εμπειρίας και ΠΕ πτυχίο πληροφορικής.")
    answered = match(first, [201])
    later = keyed(term("STAFF", "Υπεύθυνος έργου με τουλάχιστον 5 έτη εμπειρίας και ΠΕ πτυχίο πληροφορικής.",
                       doc=str(uuid4())))
    assert check_term(later, context(MANAGER, matches=[answered])).status == "MET"
    more = keyed(term("STAFF", "Υπεύθυνος έργου με τουλάχιστον 15 έτη εμπειρίας και ΠΕ πτυχίο πληροφορικής.",
                      doc=str(uuid4())))
    short = check_term(more, context(MANAGER, matches=[answered]))
    assert short.status == "UNREVIEWED" and "15 έτη" in short.reason
    # A team with several figures keeps them as words: reused only for the same figures.
    team = "Υπεύθυνος έργου 10 έτη και αναπληρωτής 5 έτη."
    team_match = match(term("STAFF", team), [201, 202])
    other_team = keyed(term("STAFF", team.replace("5 έτη", "8 έτη"), doc=str(uuid4())))
    assert check_term(other_team, context(MANAGER, JUNIOR, matches=[team_match])).status == "UNREVIEWED"


def test_never_not_met_and_the_matrix_cites_the_facts():
    item = term("EXPERIENCE", ERP_TERM)
    answered = match(item, [101, 102])
    rows = matrix([item], [], [ERP_1, ERP_2], context(ERP_1, ERP_2, matches=[answered]))
    assert (rows[0]["status"], rows[0]["proof"], rows[0]["proof_ids"]) == ("MET", 101, [101, 102])
    assert rows[0]["fact_check"]["match"] == 900
    unanswered = matrix([item], [], [OLD], context(OLD))[0]
    assert unanswered["status"] == "UNREVIEWED" and unanswered["fact_check"]["candidates"] == [103]
