"""A tender in lots: each lot may pass on its own while two together fail.
The lot plan checks every combination with the same turnover and bank-limit
checks as the whole tender, and decides only when every reading agrees."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from services.product.fact_check import MET, OPEN, Context, numbers_on_page
from services.product.lots import NOT_APPLICABLE, NOT_MET, UNSURE, lot_key, lots_of, names, plan
from services.product.qualification import matrix, term_key

DEADLINE = date(2027, 1, 15)  # the last closed year is 2026: 2023-2026 count
DOC = str(uuid4())

TWO_LOTS = [
    {"id": "1", "title": "Λογισμικό", "value_net": 30000, "value_gross": None},
    {"id": "2", "title": "Υποστήριξη", "value_net": 10000, "value_gross": None},
]
TURNOVER_TERM = ("Ο μέσος ετήσιος γενικός κύκλος εργασιών των τριών (3) τελευταίων χρήσεων να είναι "
                 "τουλάχιστον ίσος με το διπλάσιο (200%) της εκτιμώμενης αξίας, χωρίς ΦΠΑ, του τμήματος "
                 "ή των τμημάτων για τα οποία υποβάλλεται προσφορά.")
GUARANTEE_TERM = ("Εγγύηση συμμετοχής ύψους 2% της εκτιμώμενης αξίας, χωρίς ΦΠΑ, του τμήματος ή των "
                  "τμημάτων για τα οποία υποβάλλεται προσφορά.")


def fact(seq, category, *, amount, year=None):
    return dict(seq=seq, category=category, title=category, value="", amount_eur=str(amount), period_year=year,
                valid_from="2020-01-01", expires=None, valid=True, register=True, partner_id=None)


def turnover(amount):
    return [fact(10 + year - 2020, "TURNOVER", amount=amount, year=year) for year in range(2020, 2027)]


def guarantee(amount):
    return fact(40, "GUARANTEE", amount=amount)


def term(kind, text, rule, *, lots=(), amounts=(), page=2):
    item = dict(kind=kind, title=text[:60], description=text, threshold=None, source="AI_READING",
                requirement_type="FINANCIAL", evidence_document_id=DOC, evidence_page=page, source_excerpt=text,
                mandatory=True, status="UNREVIEWED", lots=list(lots), lot_rule=rule,
                lot_amounts=[{"lot": lot, "amount": amount} for lot, amount in amounts])
    return dict(item, term=term_key(item))


def context(*facts, listed=TWO_LOTS, max_lots=None, pages=None):
    return Context(facts=list(facts), horizon=DEADLINE, page_numbers=pages or {}, lots=lots_of(listed),
                   max_lots=max_lots)


def by_lots(found):
    return {combo.lots: combo.status for combo in found.combinations}


def test_each_lot_alone_passes_but_not_both_together():
    terms = [term("TURNOVER", TURNOVER_TERM, "SHARE"), term("GUARANTEE", GUARANTEE_TERM, "SHARE")]
    found = plan(terms, context(*turnover(70_000), guarantee(700)))

    # Lot 1: 60.000 turnover, 600 guarantee; lot 2: 20.000 and 200; both: 80.000 and 800.
    assert by_lots(found) == {("1",): MET, ("2",): MET, ("1", "2"): NOT_MET}
    assert found.sentence == "Μπορείτε να διεκδικήσετε: Τμήμα 1 ή Τμήμα 2, όχι και τα δύο."
    both = next(combo for combo in found.combinations if combo.lots == ("1", "2"))
    assert both.net == Decimal(40000)
    assert any("κάτω από το όριο" in reason for reason in both.reasons)
    # For the tender as a whole both terms are met: some choice of lots meets them.
    turnover_check, guarantee_check = (found.term_checks[t["term"]] for t in terms)
    assert turnover_check.status == guarantee_check.status == MET
    assert turnover_check.reason == found.sentence
    assert set(turnover_check.facts) == {13, 14, 15, 16}


def test_the_guarantee_never_rules_a_combination_out():
    terms = [term("TURNOVER", TURNOVER_TERM, "SHARE"), term("GUARANTEE", GUARANTEE_TERM, "SHARE")]
    found = plan(terms, context(*turnover(1_000_000), guarantee(100)))

    # The bank limit can be raised: open, never "not met".
    assert set(by_lots(found).values()) == {UNSURE}
    # What the tender page shows: a combination is met, not met or open.
    assert UNSURE == "OPEN" and {combo.as_dict()["status"] for combo in found.combinations} == {"OPEN"}
    assert found.term_checks[terms[1]["term"]].status == OPEN
    assert found.sentence.startswith("Δεν μπορούμε ακόμη να πούμε")


def test_a_turnover_short_for_every_lot_is_not_met():
    terms = [term("TURNOVER", TURNOVER_TERM, "SHARE")]
    found = plan(terms, context(*turnover(15_000)))

    assert set(by_lots(found).values()) == {NOT_MET}
    assert found.sentence == "Δεν καλύπτετε τους οικονομικούς όρους ούτε για ένα τμήμα μόνο του."
    check = found.term_checks[terms[0]["term"]]
    assert check.status == "MISSING" and check.reason.startswith("Ούτε για ένα τμήμα μόνο του:")
    assert check.action


def test_only_the_smaller_lot():
    found = plan([term("TURNOVER", TURNOVER_TERM, "SHARE")], context(*turnover(50_000)))

    assert by_lots(found) == {("1",): NOT_MET, ("2",): MET, ("1", "2"): NOT_MET}
    assert found.sentence == "Μπορείτε να διεκδικήσετε: Τμήμα 2, όχι και τα δύο."


def test_a_share_without_the_vat_basis_counts_both_values():
    # "Προϋπολογισμός" without "χωρίς ΦΠΑ" may be with VAT: 2 x 37.200 = 74.400 for lot 1,
    # so 70.000 is not enough to say "met". ("Εκτιμώμενη αξία" is without VAT by law.)
    text = TURNOVER_TERM.replace("της εκτιμώμενης αξίας, χωρίς ΦΠΑ,", "του προϋπολογισμού")
    found = plan([term("TURNOVER", text, "SHARE")], context(*turnover(70_000)))

    assert by_lots(found)[("1",)] == UNSURE
    assert by_lots(found)[("2",)] == MET


def test_lots_that_give_only_one_of_the_two_values():
    listed = [{"id": "1", "value_net": 30000}, {"id": "2", "value_gross": 12400}]
    found = plan([term("TURNOVER", TURNOVER_TERM, "SHARE")], context(*turnover(200_000), listed=listed))

    assert set(by_lots(found).values()) == {MET}
    assert found.sentence == "Καλύπτετε τους οικονομικούς όρους για όλα τα τμήματα μαζί (2)."


def test_a_lot_without_its_value_stays_open():
    listed = [{"id": "1", "value_net": 30000}, {"id": "2"}]
    found = plan([term("TURNOVER", TURNOVER_TERM, "SHARE")], context(*turnover(200_000), listed=listed))

    assert by_lots(found) == {("1",): MET, ("2",): UNSURE, ("1", "2"): UNSURE}
    reason = next(combo.reasons for combo in found.combinations if combo.lots == ("2",))
    assert reason == ("Δεν βρέθηκε στη διακήρυξη η αξία για: Τμήμα 2.",)
    assert found.sentence == "Μπορείτε να διεκδικήσετε: Τμήμα 1· για μεγαλύτερους συνδυασμούς ελέγξτε τους όρους."


def test_a_fixed_amount_ignores_the_choice_of_lots():
    text = "Ελάχιστος ετήσιος κύκλος εργασιών 50.000,00 € για συμμετοχή σε ένα ή περισσότερα τμήματα."
    terms = [term("TURNOVER", text, "SAME")]
    found = plan(terms, context(*turnover(70_000), pages={(DOC, 2): numbers_on_page("50.000,00")}))

    assert set(by_lots(found).values()) == {MET}
    short = plan(terms, context(*turnover(40_000), pages={(DOC, 2): numbers_on_page("50.000,00")}))
    assert set(by_lots(short).values()) == {NOT_MET}
    # An amount the page does not print is not checked.
    unprinted = plan(terms, context(*turnover(70_000)))
    assert set(by_lots(unprinted).values()) == {UNSURE}


def test_per_lot_amounts_add_up_only_when_the_term_says_so():
    amounts = [("1", 60000), ("2", 20000)]
    loose = "Ελάχιστος ετήσιος κύκλος εργασιών: Τμήμα 1: 60.000 €, Τμήμα 2: 20.000 €."
    found = plan([term("TURNOVER", loose, "PER_LOT", amounts=amounts)], context(*turnover(65_000)))
    # 80.000 for both if they add up, 60.000 if not: neither "met" nor "not met".
    assert by_lots(found) == {("1",): MET, ("2",): MET, ("1", "2"): UNSURE}

    summed = loose + " Για προσφορά σε περισσότερα τμήματα τα ποσά απαιτούνται αθροιστικά."
    found = plan([term("TURNOVER", summed, "PER_LOT_SUM", amounts=amounts)], context(*turnover(65_000)))
    assert by_lots(found) == {("1",): MET, ("2",): MET, ("1", "2"): NOT_MET}
    assert found.sentence == "Μπορείτε να διεκδικήσετε: Τμήμα 1 ή Τμήμα 2, όχι και τα δύο."

    # "Άθροισμα" may also mean the years added up: then the best year alone
    # is not the most lenient reading, and the pair stays open.
    total = loose + " Για προσφορά σε περισσότερα τμήματα απαιτείται το άθροισμα των αντίστοιχων ποσών."
    found = plan([term("TURNOVER", total, "PER_LOT_SUM", amounts=amounts)], context(*turnover(65_000)))
    assert by_lots(found)[("1", "2")] == UNSURE

    # The reader said "per lot" without a word that adds them up: never "not met" from the sum.
    unsaid = plan([term("TURNOVER", loose, "PER_LOT_SUM", amounts=amounts)], context(*turnover(65_000)))
    assert by_lots(unsaid)[("1", "2")] == UNSURE


def test_a_term_about_one_lot_rules_out_only_that_lot():
    text = "Για το Τμήμα 1 εγγυητική επιστολή συμμετοχής 2% της εκτιμώμενης αξίας του, χωρίς ΦΠΑ."
    terms = [term("TURNOVER", TURNOVER_TERM.replace("διπλάσιο (200%)", "δεκαπλάσιο (1000%)"), "SHARE", lots=["1"]),
             term("GUARANTEE", text, "SHARE", lots=["Τμήμα 1"])]
    found = plan(terms, context(*turnover(100_000), guarantee(1000)))

    # Lot 2 is asked for nothing; lot 1 fails on turnover (300.000).
    assert by_lots(found) == {("1",): NOT_MET, ("2",): MET, ("1", "2"): NOT_MET}
    assert found.sentence == "Μπορείτε να διεκδικήσετε: Τμήμα 2, όχι και τα δύο."
    # The lot 1 turnover does not concern a bid for lot 2; lot 1's guarantee is covered.
    lot_1 = found.term_checks[terms[0]["term"]]
    assert lot_1.status == NOT_APPLICABLE and lot_1.reason.startswith("Τμήμα 1: Κύκλος εργασιών")
    assert found.term_checks[terms[1]["term"]].status == MET

    # Without a lot that passes, the term is open, not "not met": lot 2 is still possible.
    lot_2_open = [dict(terms[0]), term("GUARANTEE", GUARANTEE_TERM, "SHARE", lots=["2"])]
    found = plan(lot_2_open, context(*turnover(100_000)))
    assert by_lots(found)[("2",)] == UNSURE
    assert found.term_checks[terms[0]["term"]].status == OPEN

    # A lot the tender does not have: open.
    stray = plan([term("TURNOVER", TURNOVER_TERM, "SHARE", lots=["7"])], context(*turnover(1_000_000)))
    assert set(by_lots(stray).values()) == {UNSURE}


def test_at_most_the_lots_one_bidder_may_offer_for():
    listed = [{"id": str(n), "value_net": 10000} for n in (1, 2, 3)]
    found = plan([term("TURNOVER", TURNOVER_TERM, "SHARE")], context(*turnover(1_000_000), listed=listed,
                                                                    max_lots=2))

    assert all(len(combo.lots) <= 2 for combo in found.combinations)
    assert len(found.combinations) == 6
    assert found.sentence == ("Μπορείτε να διεκδικήσετε: Τμήματα 1 και 2 ή Τμήματα 1 και 3 ή Τμήματα 2 και 3 "
                              "(επιτρέπεται προσφορά έως 2).")


def test_many_lots_are_checked_alone_and_all_together():
    listed = [{"id": str(n), "value_net": 1000} for n in range(1, 13)]
    found = plan([term("TURNOVER", TURNOVER_TERM, "SHARE")], context(*turnover(1_000_000), listed=listed))

    assert len(found.combinations) == 13
    assert found.sentence == "Καλύπτετε τους οικονομικούς όρους για όλα τα τμήματα μαζί (12)."


def test_no_plan_without_lots_to_choose_or_money_terms():
    terms = [term("TURNOVER", TURNOVER_TERM, "SHARE")]
    assert plan(terms, context(*turnover(70_000), listed=TWO_LOTS[:1])) is None
    assert plan(terms, context(*turnover(70_000), listed=[{"id": "1"}, {"id": "Τμήμα 1"}])) is None
    fixed = "Ελάχιστος ετήσιος κύκλος εργασιών 50.000 €."
    assert plan([term("TURNOVER", fixed, "NONE")], context(*turnover(70_000))) is None
    assert plan([dict(term("CERTIFICATE", "ISO 9001", "SHARE"))], context(*turnover(70_000))) is None


def test_lot_names_read_the_same_however_written():
    assert lot_key("Τμήμα 1") == lot_key("ΤΜΗΜΑ 1:") == lot_key("LOT-0001") == lot_key("1") == "1"
    assert lot_key("Ομάδα Α") == lot_key("A") == lot_key("ομάδα α") == "Α"
    assert lot_key("Νο 3") == "3"
    assert lot_key("ΝΟΤΙΟΣ ΤΟΜΕΑΣ") == "ΝΟΤΙΟΣ ΤΟΜΕΑΣ"
    assert names(lots_of([{"id": "Τμήμα 1"}, {"id": "Τμήμα 2"}, {"id": "Τμήμα 3"}])) == "Τμήματα 1, 2 και 3"


def test_the_checklist_takes_each_lot_terms_status_from_the_plan():
    terms = [term("TURNOVER", TURNOVER_TERM, "SHARE"), term("GUARANTEE", GUARANTEE_TERM, "SHARE")]
    plain = [{key: value for key, value in t.items() if key != "term"} for t in terms]
    checklist = matrix(plain, [], [], context(*turnover(70_000), guarantee(700)))

    assert checklist.lot_plan is not None
    assert checklist.lot_plan.sentence == "Μπορείτε να διεκδικήσετε: Τμήμα 1 ή Τμήμα 2, όχι και τα δύο."
    assert [item["status"] for item in checklist] == [MET, MET]
    assert checklist[0]["proof_ids"] == [13, 14, 15, 16]
    assert checklist[1]["proof"] == 40

    # A reviewed term keeps the review; without lots, the whole-tender check.
    review = {"kind": "REVIEW", "seq": 9, "actor_id": None,
              "payload": {"term": terms[0]["term"], "status": "MISSING", "rationale": "Όχι."}}
    reviewed = matrix(plain, [review], [], context(*turnover(70_000), guarantee(700)))
    assert reviewed[0]["status"] == "MISSING"
    single = matrix(plain, [], [], context(*turnover(70_000), guarantee(700), listed=[]))
    assert single.lot_plan is None
    assert single[0]["status"] == OPEN


# --- wordings from real tenders (30 Dec 2026) -------------------------------------

def test_a_share_of_the_lot_counts_even_when_the_reader_says_no_rule():
    text = ("Για κάθε τμήμα, μέσος ετήσιος γενικός κύκλος εργασιών τουλάχιστον ίσος με το 100% του "
            "προϋπολογισμού του αντίστοιχου τμήματος, χωρίς ΦΠΑ.")
    found = plan([term("TURNOVER", text, "NONE")], context(*turnover(35_000)))

    # 30.000 and 10.000 alone; both: 40.000 if they add up, 30.000 if each counts on its own.
    assert by_lots(found) == {("1",): MET, ("2",): MET, ("1", "2"): UNSURE}
    assert found.sentence == ("Μπορείτε να διεκδικήσετε: Τμήμα 1 ή Τμήμα 2· "
                              "για μεγαλύτερους συνδυασμούς ελέγξτε τους όρους.")
    # Counted together ("των τμημάτων"): 35.000 is short of 40.000 for both.
    together = text.replace("του αντίστοιχου τμήματος", "των τμημάτων που επιλέγει")
    assert by_lots(plan([term("TURNOVER", together, "NONE")], context(*turnover(35_000))))[("1", "2")] == NOT_MET


def test_terms_written_once_per_lot_are_taken_together():
    pages = {(DOC, 2): numbers_on_page("ΤΜΗΜΑ 1: τουλάχιστον 240.000€ ΤΜΗΜΑ 2: τουλάχιστον 88.000€")}
    terms = [term("TURNOVER", "Μέσος γενικός ετήσιος κύκλος εργασιών για το ΤΜΗΜΑ 1: τουλάχιστον 240.000€",
                  "PER_LOT", lots=["1"]),
             term("TURNOVER", "Μέσος γενικός ετήσιος κύκλος εργασιών για το ΤΜΗΜΑ 2: τουλάχιστον 88.000€",
                  "PER_LOT", lots=["2"])]

    enough_for_one = plan(terms, context(*turnover(250_000), pages=pages))
    # Both: 328.000 if they add up, 240.000 if not.
    assert by_lots(enough_for_one) == {("1",): MET, ("2",): MET, ("1", "2"): UNSURE}

    only_lot_2 = plan(terms, context(*turnover(100_000), pages=pages))
    assert by_lots(only_lot_2) == {("1",): NOT_MET, ("2",): MET, ("1", "2"): NOT_MET}
    assert only_lot_2.term_checks[terms[0]["term"]].status == NOT_APPLICABLE
    assert only_lot_2.term_checks[terms[1]["term"]].status == MET

    neither = plan(terms, context(*turnover(50_000), pages=pages))
    assert set(by_lots(neither).values()) == {NOT_MET}
    assert {check.status for check in neither.term_checks.values()} == {"MISSING"}

    # An amount the page does not print is not checked.
    unprinted = plan(terms, context(*turnover(250_000)))
    assert set(by_lots(unprinted).values()) == {UNSURE}


def test_a_lot_value_named_once_per_lot():
    listed = [{"id": "1", "value_gross": 29760}, {"id": "2", "value_gross": 58280}]
    terms = [term("TURNOVER", f"Για το Τμήμα {n} ο μέσος ετήσιος κύκλος εργασιών τουλάχιστον ίσος με την "
                              "εκτιμώμενη αξία του τμήματος.", "SAME", lots=[str(n)]) for n in (1, 2)]
    found = plan(terms, context(*turnover(50_000), listed=listed, max_lots=1))

    # Each lot alone, one lot at most: the value with VAT to say "met", without VAT to say "not met".
    assert by_lots(found) == {("1",): MET, ("2",): UNSURE}
    assert found.sentence == "Μπορείτε να διεκδικήσετε: Τμήμα 1 (επιτρέπεται προσφορά έως 1)."



def test_a_figure_the_term_prints_counts_beside_the_share():
    # The page: "150% της εκτιμώμενης αξίας (χωρίς ΦΠΑ) του τμήματος ... Ήτοι για το ΤΜΗΜΑ 1:
    # τουλάχιστον 240.000€" (150% of 161.290,32 € is 241.935,48 €).
    listed = [{"id": "1", "value_net": 161290.32}, {"id": "2", "value_net": 58709.68}]
    pages = {(DOC, 2): numbers_on_page("ΤΜΗΜΑ 1: τουλάχιστον 240.000€ για το ΤΜΗΜΑ 2: τουλάχιστον 88.000€")}
    terms = [term("TURNOVER", f"Μέσος γενικός ετήσιος κύκλος εργασιών τουλάχιστον ίσος με το 150% της εκτιμώμενης "
                              f"αξίας (χωρίς ΦΠΑ) του τμήματος. Ήτοι για το ΤΜΗΜΑ {n}: τουλάχιστον {amount}€",
                  "SHARE", lots=[str(n)]) for n, amount in ((1, "240.000"), (2, "88.000"))]

    # 240.500 €: above the printed 240.000 €, below the share's 241.935 €: neither "met" nor "not met".
    found = plan(terms, context(*turnover(240_500), listed=listed, pages=pages))
    assert by_lots(found)[("1",)] == UNSURE
    assert by_lots(found)[("2",)] == MET
    # Below both figures: not met for lot 1.
    assert by_lots(plan(terms, context(*turnover(239_000), listed=listed, pages=pages)))[("1",)] == NOT_MET
