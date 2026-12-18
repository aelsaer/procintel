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
        Signal("W-01", COMPUTABLE, "", 10, {"supplier_name": "ΑΛΦΑ ΑΕ", "streak": streak, "wins": streak}),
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


def test_go_says_when_nobody_read_the_requirements_yet() -> None:
    for requirements in ((), (requirement("TECHNICAL", "UNREVIEWED"),)):
        result = decide(facts(requirements=requirements), signals("OPEN"))
        assert result.verdict == "GO"
        assert "ελέγξτε τις απαιτήσεις" in result.headline
        assert result.certainty == "MEDIUM"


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
    assert (early.verdict, early.decided_by) == ("CONSIDER", "NOT_ANNOUNCED")
    assert "Δεν έχει προκηρυχθεί ακόμη" in early.headline and "περίπου τους μισούς" in early.headline
    # Where newcomers never win, it is not worth watching either.
    assert decide(facts(announced=False, deadline=None), signals("LOCKED")).verdict == "SKIP"
    assert decide(facts(announced=True), signals("OPEN")).verdict == "GO"


def test_dates_are_shown_as_people_in_greece_read_them() -> None:
    assert greek_day(datetime(2026, 12, 30, 22, 0, tzinfo=timezone.utc)) == "30/12/2026"  # midnight ends the 30th
    assert greek_day(datetime(2026, 12, 30, 23, 30, tzinfo=timezone.utc)) == "31/12/2026"
    assert greek_day(datetime(2026, 7, 22, 12, 0, tzinfo=timezone.utc)) == "22/07/2026"


def test_the_five_answers_are_always_there_and_admit_what_is_missing() -> None:
    answers = {answer.key: answer for answer in decide(facts(requirements=()), None).answers}
    assert list(answers) == ["can_bid", "can_win", "price", "buyer", "rivals"]
    assert {answers[key].tone for key in ("can_win", "price", "buyer", "rivals")} == {"UNKNOWN"}
    assert "δεν έχουν ελεγχθεί" in answers["can_bid"].answer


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
