"""The bid-or-skip rules, one case per rule and the order they apply in."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from services.analytics.bid_signals import COMPUTABLE, INSUFFICIENT_DATA, BidSignals, Signal
from services.product.verdict import TenderFacts, decide, greek_day, profile_fit

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
OPEN_DEADLINE = NOW + timedelta(days=20)
MET = {"requirement_type": "TECHNICAL", "title": "Εμπειρία", "status": "MET", "mandatory": True}


def requirement(kind: str, status: str, title: str = "ISO 9001") -> dict:
    return {"requirement_type": kind, "title": title, "status": status, "mandatory": True}


def facts(**changes) -> TenderFacts:
    base = dict(now=NOW, deadline=OPEN_DEADLINE, budget=Decimal(100000), field_match=True, requirements=(MET,))
    return TenderFacts(**{**base, **changes})


def signals(winnability: str, *, streak: int = 1, months: int = 30, group: int = 40,
            extra: list[Signal] | None = None) -> BidSignals:
    chance = {"OPEN": 48.0, "CONTESTED": 13.0, "LOCKED": 3.0}[winnability]
    rows = [
        Signal("W-01", COMPUTABLE, "", 10,
               {"supplier_id": "alfa", "supplier_name": "ΑΛΦΑ ΑΕ", "streak": streak, "wins": streak}),
        Signal("W-03", COMPUTABLE, "", group, {"newcomer_wins": 1, "newcomer_rate_pct": 35.0}),
        *(extra or []),
    ]
    return BidSignals(
        process_id="p", as_of=date(2026, 12, 1), group="CPV 7731 · EL30", period_from=date(2023, 12, 1),
        group_size=group, winnability=winnability, winnability_reasons=["λόγος"], signals=rows, history_months=months,
        newcomer_chance_pct=chance, newcomer_chance_tenders=300,
    )


def unknown(*, months: int = 4, group: int = 12, blocked: bool = True) -> BidSignals:
    rows = [Signal("W-03", INSUFFICIENT_DATA, "", group, {"history_months": months} if blocked else {})]
    return BidSignals(
        process_id="p", as_of=date(2026, 12, 1), group="CPV 7731", period_from=date(2023, 12, 1), group_size=group,
        winnability="UNKNOWN", winnability_reasons=["λίγο ιστορικό"], signals=rows, history_months=months,
    )


def test_open_market_in_our_field_is_a_go() -> None:
    result = decide(facts(), signals("OPEN"))
    assert (result.verdict, result.decided_by, result.certainty) == ("GO", "GOOD_ODDS", "HIGH")
    assert "περίπου τους μισούς" in result.headline
    assert result.recommendation == "BID"


def test_review_when_nobody_read_the_requirements_yet() -> None:
    for requirements in ((), (requirement("TECHNICAL", "UNREVIEWED"),)):
        result = decide(facts(requirements=requirements), signals("OPEN"))
        assert result.verdict == "CONSIDER"
        assert "ελέγξτε τις απαιτήσεις" in result.headline
        assert result.certainty == "LOW"


def test_one_company_that_gets_everything_is_a_skip_and_is_named() -> None:
    result = decide(facts(), signals("LOCKED", streak=5))
    assert (result.verdict, result.decided_by) == ("SKIP", "SAME_WINNER")
    assert "ΑΛΦΑ ΑΕ" in result.headline and "τελευταίες 5 φορές" in result.headline and "3 στους 100" in result.headline
    assert result.recommendation == "NO_BID"


def test_buyer_that_only_uses_known_suppliers_is_a_skip_without_blaming_one() -> None:
    result = decide(facts(), signals("LOCKED"))
    assert (result.verdict, result.decided_by) == ("SKIP", "CLOSED_TO_NEWCOMERS")
    assert "ήδη ξέρει" in result.headline and "ΑΛΦΑ ΑΕ" not in result.headline


def test_locked_market_is_a_skip_even_with_a_partner_gap() -> None:
    result = decide(facts(requirements=(requirement("TECHNICAL", "MISSING"),)), signals("LOCKED"))
    assert result.verdict == "SKIP"


def test_short_history_is_usable_but_never_certain() -> None:
    assert decide(facts(), signals("OPEN", months=4)).certainty == "LOW"
    assert decide(facts(), signals("LOCKED", months=4)).certainty == "MEDIUM"


@pytest.mark.parametrize(("changes", "rule"), [
    ({"deadline": NOW - timedelta(days=1)}, "DEADLINE_PASSED"),
    ({"cancelled": True}, "CANCELLED"),
    ({"awarded": True, "awarded_to": "ΒΗΤΑ ΑΕ", "awarded_on": date(2026, 12, 2)}, "ALREADY_AWARDED"),
    ({"field_match": False}, "OUT_OF_FIELD"),
    ({"amount_min": Decimal(200000)}, "TOO_SMALL"),
    ({"requirements": (requirement("LEGAL", "MISSING"),)}, "NOT_ELIGIBLE"),
])
def test_facts_that_rule_a_tender_out_beat_a_good_market(changes: dict, rule: str) -> None:
    result = decide(facts(**changes), signals("OPEN"))
    assert (result.verdict, result.decided_by, result.certainty) == ("SKIP", rule, "HIGH")


def test_notices_that_disagree_about_the_deadline_are_not_a_flat_no() -> None:
    result = decide(facts(deadline=NOW - timedelta(days=9), last_deadline=NOW + timedelta(days=9)), signals("OPEN"))
    assert (result.verdict, result.decided_by) == ("CONSIDER", "DEADLINE_UNCLEAR")
    assert "08/12/2026" in result.headline and "26/12/2026" in result.headline
    both_over = facts(deadline=NOW - timedelta(days=9), last_deadline=NOW - timedelta(days=2))
    assert decide(both_over, signals("OPEN")).decided_by == "DEADLINE_PASSED"


def test_gap_a_partner_can_cover() -> None:
    result = decide(facts(requirements=(requirement("CERTIFICATE", "MISSING"), MET)), signals("OPEN"))
    assert (result.verdict, result.partner_for) == ("GO_WITH_PARTNER", ["ISO 9001"])
    assert "ISO 9001" in result.headline


def test_other_gap_needs_thought() -> None:
    result = decide(facts(requirements=(requirement("DELIVERABLE", "PARTIAL"),)), signals("OPEN"))
    assert (result.verdict, result.decided_by) == ("CONSIDER", "OPEN_GAP")


def test_too_large_or_too_far_means_partner() -> None:
    assert decide(facts(amount_max=Decimal(50000)), signals("OPEN")).decided_by == "TOO_LARGE_ALONE"
    assert decide(facts(region_match=False), signals("OPEN")).decided_by == "OUT_OF_REGION"


def test_contested_market_needs_thought_and_names_a_long_streak() -> None:
    weak = decide(facts(), signals("CONTESTED", streak=4))
    assert (weak.verdict, weak.decided_by) == ("CONSIDER", "WEAK_ODDS")
    assert "ΑΛΦΑ ΑΕ" in weak.headline
    assert "ΑΛΦΑ ΑΕ" not in decide(facts(), signals("CONTESTED")).headline


def test_thin_history_never_becomes_a_go_or_a_skip() -> None:
    result = decide(facts(), unknown())
    assert (result.verdict, result.certainty) == ("CONSIDER", "LOW")
    assert "4 μήνες" in result.headline
    assert "1 μήνα" in decide(facts(), unknown(months=1)).headline
    assert "3 παρόμοιες" in decide(facts(), unknown(months=30, group=3, blocked=False)).headline
    for none in (None, unknown(group=0)):
        assert "δεν υπάρχουν παρόμοιες" in decide(facts(), none).headline


def test_empty_profile_is_not_a_match() -> None:
    result = decide(facts(field_match=None), signals("OPEN"))
    assert (result.verdict, result.decided_by) == ("CONSIDER", "NO_PROFILE")


def test_little_time_left() -> None:
    soon = decide(facts(deadline=NOW + timedelta(days=3)), signals("OPEN"))
    assert (soon.verdict, soon.decided_by) == ("CONSIDER", "LITTLE_TIME")
    assert "λήγει στις 20/12/2026" in soon.headline
    assert decide(facts(deadline=NOW + timedelta(days=5)), signals("OPEN")).verdict == "GO"


def test_a_request_for_funds_is_not_a_call_for_bids_yet() -> None:
    early = decide(facts(announced=False, deadline=None), signals("OPEN"))
    assert (early.verdict, early.decided_by) == ("WATCH", "NOT_ANNOUNCED")
    assert "Δεν έχει προκηρυχθεί ακόμη" in early.headline and "περίπου τους μισούς" in early.headline
    # Where newcomers never win, it is not worth watching either.
    assert decide(facts(announced=False, deadline=None), signals("LOCKED")).verdict == "SKIP"
    assert decide(facts(announced=True), signals("OPEN")).verdict == "GO"


def test_dates_are_shown_as_people_in_greece_read_them() -> None:
    assert greek_day(datetime(2026, 12, 30, 22, 0, tzinfo=timezone.utc)) == "30/12/2026"  # midnight ends the 30th
    assert greek_day(datetime(2026, 12, 30, 23, 30, tzinfo=timezone.utc)) == "31/12/2026"
    assert greek_day(datetime(2026, 7, 22, 12, 0, tzinfo=timezone.utc)) == "22/07/2026"


def test_the_six_answers_are_always_there_and_admit_what_is_missing() -> None:
    answers = {answer.key: answer for answer in decide(facts(requirements=()), None).answers}
    assert list(answers) == ["can_bid", "can_win", "price", "buyer", "rivals", "worth"]
    assert {answers[key].tone for key in ("can_win", "price", "buyer", "rivals", "worth")} == {"UNKNOWN"}
    assert "δεν έχουν ελεγχθεί" in answers["can_bid"].answer
    assert "κοστίζει μια προσφορά" in answers["worth"].answer


def test_price_answer_turns_the_discount_into_euros() -> None:
    price = Signal("P-01", COMPUTABLE, "", 24, {"p25": 9.0, "median": 12.0, "p75": 17.0, "min": 0.0, "max": 40.0})
    answer = next(a for a in decide(facts(), signals("OPEN", extra=[price])).answers if a.key == "price")
    assert "9–17%" in answer.answer
    assert "83.000 € έως 91.000 €" in answer.answer
    flat = Signal("P-01", COMPUTABLE, "", 24, {"p25": -3.0, "median": 0.0, "p75": 0.0, "min": -9.0, "max": 4.0})
    answer = next(a for a in decide(facts(), signals("OPEN", extra=[flat])).answers if a.key == "price")
    assert "σχεδόν όλο τον προϋπολογισμό" in answer.answer


def test_buyer_answer_warns_about_slow_payment_and_one_favourite() -> None:
    extra = [
        Signal("B-03", COMPUTABLE, "", 9, {"buyer_median_days": 210.0, "group_median_days": 90.0}),
        Signal("B-01", COMPUTABLE, "", 9, {"top_share_pct": 20.0, "top_supplier_name": "ΒΗΤΑ ΑΕ",
                                            "value_top_share_pct": 71.0, "value_top_supplier_name": "ΑΛΦΑ ΑΕ"}),
    ]
    answer = next(a for a in decide(facts(), signals("OPEN", extra=extra)).answers if a.key == "buyer")
    assert answer.tone == "WARN"
    assert "210 ημέρες" in answer.answer and "ΑΛΦΑ ΑΕ" in answer.answer and "71% των χρημάτων" in answer.answer


def test_rivals_answer_does_not_call_a_single_win_a_habit() -> None:
    def rivals(*wins: int) -> str:
        found = [{"supplier_name": f"ΕΤ {i}", "wins": w, "won_at_buyer": i == 0} for i, w in enumerate(wins)]
        extra = [Signal("W-06", COMPUTABLE, "", 9, {"competitors": found})]
        return next(a for a in decide(facts(), signals("OPEN", extra=extra)).answers if a.key == "rivals").answer

    assert "Κερδίζουν συχνότερα" in rivals(4, 2, 1) and "ΕΤ 2" not in rivals(4, 2, 1)
    assert "έχει κερδίσει και εδώ" in rivals(4, 2, 1)
    assert "πάνω από μία φορά" in rivals(1, 1)


PROFILE = {
    "cpv_prefixes": ["7731"], "keywords": [], "excluded_cpv_prefixes": [], "excluded_keywords": [],
    "nuts_codes": ["EL30"], "municipality": None, "taxonomy_match_mode": "ANY",
}


def test_profile_fit_answers_field_and_region_separately() -> None:
    def fit(profile, cpv=("77312000",), nuts=("EL303",)):
        return profile_fit(profile, title="Αποψίλωση", cpv_codes=cpv, nuts_codes=nuts, location_names=())

    assert fit(PROFILE) == (True, True)
    assert fit(PROFILE, cpv=("30200000",), nuts=("EL52",)) == (False, False)
    assert fit(PROFILE, nuts=()) == (True, None)
    assert fit({**PROFILE, "cpv_prefixes": []}) == (None, True)
    assert fit(None) == (None, None)


def test_profile_fit_reads_only_the_main_code_of_a_budget_request() -> None:
    codes = ("03100000-2", "09211000-1", "15800000-6", "30192000-1", "44111000-1", "77312000-6")

    def fit(main):
        return profile_fit(
            PROFILE, title="ΠΡΩΤΟΓΕΝΕΣ ΣΤΟ ΕΡΓΟ ΑΝΥΠΕΠ 2027", cpv_codes=codes, main_cpv_codes=main,
            nuts_codes=("EL303",), location_names=(),
        )

    assert fit(("03100000-2",)) == (False, True)
    assert fit(("77312000-6",)) == (True, True)


# --- what bidding is worth --------------------------------------------------

DISCOUNT = Signal("P-01", COMPUTABLE, "", 24, {"p25": 5.0, "median": 10.0, "p75": 15.0, "min": 0.0, "max": 30.0})


def worth(result) -> object:
    return next(answer for answer in result.answers if answer.key == "worth")


def test_a_tender_whose_profit_cannot_pay_for_the_offer_is_a_skip() -> None:
    # 100.000 € net, winners give 10% off, 1% margin: 900 € kept against 1.500 € to prepare.
    result = decide(
        facts(budget_net=Decimal(100000), bid_cost=Decimal(1500), margin_pct=Decimal(1)),
        signals("OPEN", extra=[DISCOUNT]),
    )
    assert (result.verdict, result.decided_by, result.certainty) == ("SKIP", "COSTS_MORE_THAN_IT_EARNS", "MEDIUM")
    assert "900 €" in result.headline and "1.500 €" in result.headline
    assert worth(result).tone == "BAD"


def test_odds_too_low_for_the_cost_is_a_skip_even_in_the_best_case() -> None:
    # 9.000 € kept if won; 2.000 € per offer means winning 1 in 4. Newcomers win about 1 in 8 together.
    result = decide(
        facts(budget_net=Decimal(100000), bid_cost=Decimal(2000), margin_pct=Decimal(10)),
        signals("CONTESTED", extra=[DISCOUNT]),
    )
    assert (result.verdict, result.decided_by) == ("SKIP", "NOT_WORTH_COST")
    assert "1 στους 4" in result.headline
    assert worth(result).tone == "BAD" and "ούτε στην καλύτερη περίπτωση" in worth(result).answer


def test_a_tender_that_pays_back_easily_keeps_its_verdict_and_says_so() -> None:
    result = decide(
        facts(budget_net=Decimal(100000), bid_cost=Decimal(500), margin_pct=Decimal(10)),
        signals("OPEN", extra=[DISCOUNT]),
    )
    assert (result.verdict, result.decided_by) == ("GO", "GOOD_ODDS")
    answer = worth(result)
    assert answer.tone == "GOOD"
    assert "9.000 €" in answer.answer and "1 στους 18" in answer.answer and "όλες μαζί" in answer.answer


def test_without_vat_free_amount_the_budget_is_taken_without_standard_vat() -> None:
    result = decide(facts(budget=Decimal(124000), bid_cost=Decimal(500), margin_pct=Decimal(10)), signals("OPEN"))
    assert "10.000 €" in worth(result).answer


def test_direct_awards_are_not_judged_by_the_cost_of_a_tender() -> None:
    result = decide(
        facts(access={"INVITATION":"CONFIRMED"}, procedure="Απευθείας ανάθεση", budget_net=Decimal(10000), bid_cost=Decimal(5000), margin_pct=Decimal(10)),
        signals("OPEN"),
    )
    assert result.decided_by == "GOOD_ODDS"
    assert worth(result).tone == "INFO" and "οικονομική προσφορά" in worth(result).answer
    # The money comes first: the tender page shows only the first sentence until "περισσότερα".
    assert worth(result).answer.startswith("Αν την πάρετε, σας μένουν περίπου 1.000 €.")


# --- requests that will most likely become direct awards --------------------

BAND = {"band": "10000-20000", "signed": 7000, "direct_pct": 90.7, "uninvited_pct": 52.0,
        "days_p25": 12, "days_median": 22, "days_p75": 40}


def request(**changes) -> TenderFacts:
    base = dict(announced=False, deadline=None, direct_award=BAND, requested_on=date(2026, 12, 10),
                budget_net=Decimal(15000), requirements=())
    return facts(**{**base, **changes})


def test_small_request_says_to_ask_the_buyer_before_it_signs() -> None:
    result = decide(request(), signals("OPEN"))
    assert (result.verdict, result.decided_by) == ("CHECK_INVITATION", "LIKELY_DIRECT_AWARD")
    assert "απευθείας ανάθεση" in result.headline and "19/01/2027" in result.headline
    assert "9 στα 10" in result.headline and "να σας στείλει την πρόσκληση" in result.headline


def test_direct_award_odds_are_worded_for_awards_when_compared_with_awards() -> None:
    compared = signals("OPEN")
    compared = BidSignals(**{**compared.__dict__, "group_procedures": "DIRECT"})
    result = decide(request(), compared)
    assert "απευθείας αναθέσεις, εταιρείες νέες για τον φορέα, όλες μαζί, πήραν περίπου τις μισές" in result.headline


def test_request_with_contested_odds_or_outside_the_region_is_only_worth_a_thought() -> None:
    assert decide(request(), signals("CONTESTED")).verdict == "CHECK_INVITATION"
    assert decide(request(region_match=False), signals("OPEN")).verdict == "CHECK_INVITATION"


def test_request_from_a_buyer_that_keeps_its_suppliers_is_still_a_skip() -> None:
    assert decide(request(), signals("LOCKED")).decided_by == "CLOSED_TO_NEWCOMERS"


def test_request_without_odds_still_says_what_to_do() -> None:
    result = decide(request(), unknown())
    assert (result.verdict, result.decided_by, result.certainty) == ("CHECK_INVITATION", "LIKELY_DIRECT_AWARD", "LOW")


def test_request_past_its_usual_window_may_already_be_given() -> None:
    result = decide(request(requested_on=date(2026, 10, 1)), signals("OPEN"))
    assert (result.verdict, result.certainty) == ("CHECK_INVITATION", "LOW")
    assert "μπορεί να έχει ήδη δοθεί" in result.headline


def test_large_request_still_waits_for_the_call_for_bids() -> None:
    result = decide(request(direct_award=None, budget_net=Decimal(300000)), signals("OPEN"))
    assert result.decided_by == "NOT_ANNOUNCED"


def test_a_cost_that_hardly_matters_is_said_plainly() -> None:
    result = decide(
        facts(budget_net=Decimal(400000), bid_cost=Decimal(300), margin_pct=Decimal(10)),
        signals("OPEN", extra=[DISCOUNT]),
    )
    assert "βγαίνει ακόμη κι αν κερδίζετε 1 στους 50" in worth(result).answer


# --- the company's own contracts, repeats and call-offs ----------------------

REPEAT = {"signed_on": date(2026, 2, 3), "supplier_names": ["ΒΗΤΑ ΑΕ"], "yours": False,
          "new_supplier_pct": 10.8, "same_supplier_pct": 79.4, "cases": 102, "scope": "72"}


def test_call_off_under_a_framework_agreement_is_a_skip() -> None:
    result = decide(request(call_off=True), signals("OPEN"))
    assert (result.verdict, result.decided_by, result.certainty) == ("SKIP", "FRAMEWORK_CALL_OFF", "HIGH")
    assert "συμφωνίας-πλαισίου" in result.headline
    # Even a large one that would otherwise wait for a call for bids.
    assert decide(request(call_off=True, direct_award=None), signals("OPEN")).decided_by == "FRAMEWORK_CALL_OFF"


def test_repeat_of_another_suppliers_contract_names_it_and_is_only_worth_a_thought() -> None:
    result = decide(request(repeat=REPEAT), signals("OPEN"))
    assert (result.verdict, result.decided_by) == ("CHECK_INVITATION", "CURRENT_SUPPLIER")
    assert "ΒΗΤΑ ΑΕ" in result.headline and "03/02/2026" in result.headline
    assert "(CPV 72)" in result.headline and "περίπου 1 στις 10 φορές" in result.headline


def test_repeat_where_newcomers_almost_never_win_is_a_skip_and_open_ones_change_nothing() -> None:
    assert decide(request(repeat={**REPEAT, "new_supplier_pct": 3.1}), signals("OPEN")).verdict == "SKIP"
    assert "σχεδόν ποτέ" in decide(request(repeat={**REPEAT, "new_supplier_pct": 0.5}), signals("OPEN")).headline
    assert decide(request(repeat={**REPEAT, "new_supplier_pct": 31.4}), signals("OPEN")).decided_by == "LIKELY_DIRECT_AWARD"


def test_own_repeat_needs_invitation() -> None:
    result = decide(request(repeat={**REPEAT, "yours": True}), signals("LOCKED"))
    assert (result.verdict, result.decided_by) == ("CHECK_INVITATION", "YOUR_REPEAT")
    assert "από εσάς" in result.headline


def test_repeat_past_its_signing_window_may_already_be_given() -> None:
    result = decide(request(repeat=REPEAT, requested_on=date(2026, 10, 1)), signals("OPEN"))
    assert (result.verdict, result.decided_by, result.certainty) == ("CHECK_INVITATION", "LIKELY_DIRECT_AWARD", "LOW")


def test_the_buyers_current_supplier_is_told_to_go_not_that_the_door_is_closed() -> None:
    result = decide(facts(own_supplier_ids=frozenset({"alfa"})), signals("LOCKED", streak=5))
    assert (result.verdict, result.decided_by) == ("GO", "YOUR_BUYER")
    assert "τις τελευταίες 5 φορές" in result.headline and "ΑΛΦΑ" not in result.headline


def test_a_buyer_that_knows_the_company_is_worth_a_thought_even_when_closed_to_newcomers() -> None:
    known = {"awards": 2, "last_on": date(2026, 11, 30)}
    result = decide(facts(own_supplier_ids=frozenset({"itml"}), known_to_buyer=known), signals("LOCKED"))
    assert (result.verdict, result.decided_by) == ("CONSIDER", "KNOWN_TO_BUYER")
    assert "2 αναθέσεις, η τελευταία στις 30/11/2026" in result.headline
    can_win = next(a for a in result.answers if a.key == "can_win")
    assert "σας γνωρίζει" in can_win.answer and can_win.tone == "WARN"
    # Another company's long streak still decides.
    assert decide(facts(known_to_buyer=known), signals("LOCKED", streak=5)).decided_by == "SAME_WINNER"


def test_the_company_is_not_its_own_rival() -> None:
    found = [
        {"supplier_id": "itml", "supplier_name": "ITML", "wins": 3, "won_at_buyer": True},
        {"supplier_id": "beta", "supplier_name": "ΒΗΤΑ ΑΕ", "wins": 2, "won_at_buyer": False},
    ]
    extra = [Signal("W-06", COMPUTABLE, "", 9, {"competitors": found})]
    result = decide(facts(own_supplier_ids=frozenset({"itml"})), signals("OPEN", extra=extra))
    answer = next(a for a in result.answers if a.key == "rivals").answer
    assert "ΒΗΤΑ ΑΕ" in answer and "ITML (" not in answer and "Εσείς έχετε 3 νίκες" in answer


def test_terms_the_model_read_are_named_to_confirm_but_never_rule_out() -> None:
    from services.intelligence.requirement_reader import checklist_items

    read = checklist_items({"requirements": [
        {"kind": "GUARANTEE", "requirement": "Εγγύηση συμμετοχής", "threshold": "2%", "company_status": "UNKNOWN"},
        {"kind": "CERTIFICATE", "requirement": "Πιστοποίηση ISO 27001:2022", "threshold": None,
         "company_status": "NOT_MET"},
        {"kind": "TURNOVER", "requirement": "Κύκλος εργασιών", "threshold": "≥ 200.000 €", "company_status": "UNKNOWN"},
        {"kind": "REGISTRATION", "requirement": "Εγγραφή στο ΓΕΜΗ", "threshold": None, "company_status": "MET",
         "document_id": "d", "page_number": 2, "quote": "ΓΕΜΗ", "quote_found": "EXACT"},
    ]})
    result = decide(facts(requirements=tuple(read)), signals("OPEN"))
    # The model's "not met" alone never makes it a Skip or a gap.
    assert (result.verdict, result.decided_by) == ("CONSIDER", "REVIEW_REQUIREMENTS")
    assert result.headline.endswith("Επιβεβαιώστε ότι έχετε: Κύκλος εργασιών: ≥ 200.000 €, ISO 27001:2022.")
    answers = {answer.key: answer for answer in result.answers}
    assert answers["can_bid"].answer.endswith(
        "Διαβάσαμε τους όρους της διακήρυξης. Επιβεβαιώστε ότι έχετε: Κύκλος εργασιών: ≥ 200.000 €, ISO 27001:2022."
    )
    assert answers["can_bid"].tone == "WARN"


def test_a_cut_off_term_ends_the_sentence_without_a_second_stop() -> None:
    from services.intelligence.requirement_reader import checklist_items

    read = checklist_items({"requirements": [
        {"kind": "OTHER", "requirement": "Ο προσφέρων πρέπει να είναι ο δημιουργός του λογισμικού " * 4,
         "threshold": None, "company_status": "UNKNOWN"},
    ]})
    answer = next(item for item in decide(facts(requirements=tuple(read)), signals("OPEN")).answers
                  if item.key == "can_bid").answer
    assert answer.endswith("…") and "…." not in answer


def test_a_buyer_awarding_this_kind_of_work_for_the_first_time_is_never_a_skip_on_odds() -> None:
    first = BidSignals(**{**signals("LOCKED").__dict__, "first_purchase": True,
                          "signals": [Signal("W-01", INSUFFICIENT_DATA, "", 0),
                                      Signal("W-03", COMPUTABLE, "", 40, {"newcomer_rate_pct": 5.0})]})
    result = decide(facts(), first)
    assert (result.verdict, result.decided_by, result.certainty) == ("CONSIDER", "FIRST_PURCHASE", "LOW")
    assert "δεν υπάρχει τωρινός ανάδοχος" in result.headline and "3 στους 100" in result.headline
    # The company the buyer already knows still comes first.
    known = {"awards": 1, "last_on": date(2026, 11, 30)}
    assert decide(facts(known_to_buyer=known), first).decided_by == "KNOWN_TO_BUYER"
    # Open odds are unaffected.
    open_first = BidSignals(**{**signals("OPEN").__dict__, "first_purchase": True})
    assert decide(facts(), open_first).decided_by == "GOOD_ODDS"


def test_incumbency_does_not_override_readiness():
    from services.intelligence.requirement_reader import checklist_items

    def existing(**kw):
        return decide(facts(own_supplier_ids=frozenset({"alfa"}), **kw), signals("LOCKED"))

    assert existing(deadline=NOW + timedelta(days=2)).decided_by == "LITTLE_TIME"
    assert existing(requirements=(requirement("CERTIFICATE", "MISSING"),)).verdict == "GO_WITH_PARTNER"
    assert existing(deadline=NOW).verdict == "SKIP"
    assert existing(amount_max=1000, region_match=False).partner_for == ["μέγεθος σύμβασης", "τοπική παρουσία"]
    for found in ("MISSING", "CLOSE", None):
        terms = checklist_items({"requirements": [{
            "kind": "REGISTRATION", "requirement": "ΓΕΜΗ", "company_status": "MET", "quote_found": found,
            "document_id": "d", "page_number": 2, "quote": "ΓΕΜΗ", "reserved_to": "X",
        }]})
        assert existing(requirements=tuple(terms)).decided_by == "REVIEW_REQUIREMENTS"


# --- the owner's answers: invited or not, and bidding against the odds ------

DIRECT = "Απευθείας ανάθεση"


def test_a_request_asks_whether_the_buyer_invited_the_company() -> None:
    for access in ({}, {"INVITATION": "UNKNOWN"}):
        result = decide(request(access=access), signals("OPEN"))
        assert (result.verdict, result.decided_by) == ("CHECK_INVITATION", "LIKELY_DIRECT_AWARD")
        assert result.asks_invitation and result.invitation == access.get("INVITATION")
    # An open tender has nothing to ask.
    assert not decide(facts(), signals("OPEN")).asks_invitation


def test_not_invited_is_a_skip_for_a_request_and_for_an_announced_direct_award() -> None:
    for tender in (request(access={"INVITATION": "REFUSED"}),
                   facts(procedure=DIRECT, access={"INVITATION": "REFUSED"})):
        result = decide(tender, signals("OPEN"))
        assert (result.verdict, result.decided_by, result.certainty) == ("SKIP", "NOT_INVITED", "HIGH")
        assert result.invitation == "REFUSED"


def test_an_invitation_lets_a_request_go_on_to_the_other_checks() -> None:
    invited = {"INVITATION": "CONFIRMED"}
    result = decide(request(access=invited, deadline=OPEN_DEADLINE, requirements=(MET,)), signals("OPEN"))
    assert (result.verdict, result.decided_by) == ("GO", "INVITED")
    assert "σας ζήτησε προσφορά" in result.headline and "όλες μαζί" in result.headline
    # The invitation's deadline is not in the records: the owner is asked for it.
    assert decide(request(access=invited), signals("OPEN")).decided_by == "NO_DEADLINE"
    # Invited, so not signed yet, even past the usual signing window.
    late = decide(request(access=invited, requested_on=date(2026, 10, 1)), signals("OPEN"))
    assert "μπορεί να έχει ήδη δοθεί" not in late.headline
    # The current supplier still decides; the answer only stops asking for the invitation.
    repeat = decide(request(access=invited, repeat=REPEAT), signals("OPEN"))
    assert (repeat.verdict, repeat.decided_by) == ("CONSIDER", "CURRENT_SUPPLIER")
    # An announced direct award without the answer asks for it.
    asked = decide(facts(procedure=DIRECT), signals("OPEN"))
    assert (asked.verdict, asked.decided_by) == ("CHECK_INVITATION", "VERIFY_INVITATION")


def test_a_skip_on_measured_odds_can_be_set_aside_with_a_reason() -> None:
    reason = "Έχουμε το μόνο πιστοποιημένο προϊόν στην περιοχή"
    for odds, rule in ((signals("LOCKED"), "CLOSED_TO_NEWCOMERS"), (signals("LOCKED", streak=5), "SAME_WINNER")):
        skipped = decide(facts(), odds)
        assert (skipped.verdict, skipped.overridable) == ("SKIP", rule)
        result = decide(facts(override=reason), odds)
        assert (result.verdict, result.decided_by, result.certainty) == ("GO", "OWNER_OVERRIDE", "LOW")
        assert reason in result.headline and "η μέτρηση λέει όχι" in result.headline
        assert "όλες μαζί" in result.headline and result.overridable is None
    # The readiness checks still apply.
    unread = decide(facts(override=reason, requirements=(requirement("TECHNICAL", "UNREVIEWED"),)), signals("LOCKED"))
    assert unread.decided_by == "REVIEW_REQUIREMENTS"


def test_the_current_suppliers_skip_can_be_set_aside_and_the_invitation_is_still_needed() -> None:
    locked = {**REPEAT, "new_supplier_pct": 3.1}
    assert decide(request(repeat=locked), signals("OPEN")).overridable == "CURRENT_SUPPLIER"
    result = decide(request(repeat=locked, override="Ο φορέας αλλάζει σύστημα"), signals("OPEN"))
    assert (result.verdict, result.decided_by) == ("CHECK_INVITATION", "OWNER_OVERRIDE")
    assert "Ζητήστε από τον φορέα πρόσκληση" in result.headline
    # A Consider from a repeat is not a Skip: there is nothing to set aside.
    assert decide(request(repeat=REPEAT), signals("OPEN")).overridable is None


def test_an_override_never_reopens_a_skip_that_rests_on_a_fact() -> None:
    reason = "Θέλουμε να μπούμε στον φορέα"
    past = decide(facts(override=reason, deadline=NOW - timedelta(days=1)), signals("LOCKED"))
    assert (past.verdict, past.decided_by, past.overridable) == ("SKIP", "DEADLINE_PASSED", None)
    refused = decide(request(override=reason, access={"INVITATION": "REFUSED"}), signals("LOCKED"))
    assert (refused.verdict, refused.decided_by) == ("SKIP", "NOT_INVITED")
    costly = decide(facts(override=reason, budget_net=Decimal(10000), bid_cost=Decimal(5000), margin_pct=Decimal(10)),
                    signals("LOCKED"))
    assert (costly.verdict, costly.decided_by) == ("SKIP", "COSTS_MORE_THAN_IT_EARNS")


def test_a_tender_in_lots_says_which_lots_to_bid_for() -> None:
    sentence = "Μπορείτε να διεκδικήσετε: Τμήμα 1 ή Τμήμα 2, όχι και τα δύο."
    answers = {answer.key: answer for answer in decide(facts(lots=sentence), signals("OPEN")).answers}
    assert sentence in answers["can_bid"].answer
    assert answers["can_bid"].tone == "GOOD"
    plain = {answer.key: answer for answer in decide(facts(), signals("OPEN")).answers}
    assert "Τμήμα" not in plain["can_bid"].answer
