import uuid
from datetime import date, timedelta
from decimal import Decimal

from services.analytics.bid_signals import (
    COMPUTABLE,
    CONTESTED,
    INSUFFICIENT_DATA,
    LOCKED,
    OPEN,
    UNKNOWN,
    AwardedProcess,
    build_signals,
    classify_winnability,
    incumbent_streak,
    newcomer_wins,
    winner_shares,
)

BUYER = uuid.uuid4()
A, B, C, D, E = (uuid.uuid4() for _ in range(5))


def award(day: int, *suppliers, buyer=BUYER, **extra) -> AwardedProcess:
    return AwardedProcess(process_id=uuid.uuid4(), buyer_entity_id=buyer,
                          awarded_on=date(2026, 1, 1) + timedelta(days=day), supplier_ids=tuple(suppliers), **extra)


def test_incumbent_streak_counts_the_unbroken_recent_run():
    history = [award(1, A), award(2, A), award(3, B), award(4, A), award(5, A), award(6, A)]
    assert incumbent_streak(history) == (A, 3, 5)
    assert incumbent_streak([]) == (None, 0, 0)


def test_newcomer_is_a_supplier_without_an_earlier_award_from_that_buyer():
    group = [award(10, A), award(20, B), award(30, A)]
    first = {(BUYER, A): date(2026, 1, 11), (BUYER, B): date(2025, 6, 1)}
    # A's first award is the day-10 one (newcomer); B won before; A's day-30 win is a repeat.
    assert newcomer_wins(group, first) == 1


def test_synthetic_buyer_four_wins_by_a_and_one_newcomer():
    # Backlog acceptance: five comparable tenders, four won by A, one by newcomer B.
    group = [award(1, A), award(2, A), award(3, B), award(4, A), award(5, A)]
    first = {(BUYER, A): date(2026, 1, 2), (BUYER, B): date(2026, 1, 4)}
    assert newcomer_wins(group, first) == 2  # A's very first win also counts as a newcomer win
    distinct, top, share, hhi = winner_shares(group)
    assert (distinct, top, share, hhi) == (2, A, 80.0, 6800.0)
    assert incumbent_streak(group) == (A, 2, 4)


def test_winnability_bands():
    assert classify_winnability(incumbent_run=4, newcomer_rate=10, top_share=70, distinct_winners=3)[0] == LOCKED
    assert classify_winnability(incumbent_run=1, newcomer_rate=40, top_share=20, distinct_winners=8)[0] == OPEN
    assert classify_winnability(incumbent_run=2, newcomer_rate=20, top_share=40, distinct_winners=4)[0] == CONTESTED
    assert classify_winnability(incumbent_run=0, newcomer_rate=None, top_share=None, distinct_winners=0)[0] == UNKNOWN


def test_small_groups_report_insufficient_data_instead_of_numbers():
    signals, band, _ = build_signals(target={"submission_window_days": 10}, group=[award(1, A), award(2, B)],
                                     buyer_history=[], buyer_comparable=[], first_award_by_pair={}, names={})
    by_code = {signal.code: signal for signal in signals}
    assert by_code["W-02"].status == INSUFFICIENT_DATA and "δείγμα 2" in by_code["W-02"].explanation
    assert by_code["P-01"].status == INSUFFICIENT_DATA
    assert band == UNKNOWN


def test_full_signal_set_on_an_open_market():
    suppliers = [A, B, C, D, E, A]
    group = [
        award(i, supplier, buyer=uuid.uuid4(), max_bids=3 + i, discount=Decimal("0.10") + Decimal(i) / 100,
              window_days=20 + i, payment_delay_days=60 + i)
        for i, supplier in enumerate(suppliers)
    ]
    first = {(item.buyer_entity_id, item.supplier_ids[0]): item.awarded_on for item in group}
    history = [award(i, s, payment_delay_days=50) for i, s in enumerate([A, B, C, D, E])]
    signals, band, reasons = build_signals(
        target={"submission_window_days": 8}, group=group, buyer_history=history, buyer_comparable=history[:2],
        first_award_by_pair=first, names={A: "ACME ΑΕ"},
    )
    by_code = {signal.code: signal for signal in signals}
    assert all(by_code[code].status == COMPUTABLE for code in ("W-01", "W-02", "W-03", "W-04", "B-01", "B-03", "P-01", "T-01"))
    assert by_code["W-03"].value["newcomer_rate_pct"] == 100.0
    assert by_code["T-01"].value["unusually_short"] is True
    assert by_code["P-01"].value["median"] > 10
    assert band == OPEN and "νέοι προμηθευτές" in reasons[0]
    assert "ACME ΑΕ" in by_code["W-02"].explanation


def test_locked_market_turns_bid_into_conditional_with_the_numbers():
    from services.product.bid_report import apply_winnability, _report_lines

    recommendation, reasons = apply_winnability(
        "BID", ["Η καταλληλότητα υπερβαίνει τα όρια."],
        winnability=LOCKED, winnability_reasons=["Ο ίδιος ανάδοχος κέρδισε τις 4 τελευταίες."],
    )
    assert recommendation == "CONDITIONAL"
    assert reasons[0].startswith("Χαμηλές πιθανότητες") and "4 τελευταίες" in reasons[0]
    assert apply_winnability("BID", [], winnability=OPEN, winnability_reasons=["Ανοιχτή αγορά"]) == ("BID", ["Ανοιχτή αγορά"])
    assert apply_winnability("NO_BID", [], winnability=LOCKED, winnability_reasons=["x"])[0] == "NO_BID"
    lines = _report_lines({"title": "T", "winnability": LOCKED, "bid_signals": {
        "group": "CPV 3021 · EL43", "group_size": 9, "period_from": "2023-03-01",
        "signals": [{"code": "W-01", "explanation": "Τελευταίος ανάδοχος: ACME"}]}})
    assert any(line.startswith("CAN I WIN? LOCKED (CPV 3021 · EL43, 9 comparable awards") for line in lines)
    assert "- W-01: Τελευταίος ανάδοχος: ACME" in lines


def test_covered_months_stop_at_the_first_thin_month():
    from services.analytics.bid_signals import covered_months_before

    counts = {date(2026, m, 1): 1000 for m in (6, 7, 8, 9)} | {date(2026, 5, 1): 50, date(2025, 1, 1): 900}
    assert covered_months_before(date(2026, 10, 15), counts) == 4  # Sep..Jun; May is a crawl gap
    assert covered_months_before(date(2026, 6, 2), counts) == 0
    assert covered_months_before(date(2026, 6, 2), {}) == 0


def test_short_history_gives_unknown_instead_of_a_misleading_open_market():
    group = [award(i, s, buyer=uuid.uuid4()) for i, s in enumerate([A, B, C, D, E, A])]
    first = {(item.buyer_entity_id, item.supplier_ids[0]): item.awarded_on for item in group}
    signals, band, reasons = build_signals(
        target={}, group=group, buyer_history=[], buyer_comparable=[], first_award_by_pair=first, names={},
        history_months=3,
    )
    by_code = {signal.code: signal for signal in signals}
    assert band == UNKNOWN and "3 μήνες" in reasons[0]
    assert by_code["W-03"].status == INSUFFICIENT_DATA
    assert by_code["W-02"].status == COMPUTABLE  # facts about the visible awards stay available


def test_names_and_bad_windows_are_cleaned_for_display():
    from services.analytics.bid_signals import display_name

    assert display_name("ΚΟΡΚΙΔΑΣ,,ΑΝΔΡΕΑΣ,ΓΕΩΡΓΙΟΣ") == "ΚΟΡΚΙΔΑΣ ΑΝΔΡΕΑΣ ΓΕΩΡΓΙΟΣ"
    group = [award(i, s, buyer=uuid.uuid4(), window_days=20) for i, s in enumerate([A, B, C, D, E])]
    signals, _, _ = build_signals(target={"submission_window_days": -14}, group=group, buyer_history=[],
                                  buyer_comparable=[], first_award_by_pair={}, names={})
    t01 = next(signal for signal in signals if signal.code == "T-01")
    assert t01.status == INSUFFICIENT_DATA and "-14" not in t01.explanation


def test_procedure_categories_from_real_khmdhs_labels():
    from services.analytics.bid_signals import procedure_category

    assert procedure_category("Απευθείας ανάθεση") == "DIRECT"
    assert procedure_category("Ανοιχτή διαδικασία") == "OPEN"
    assert procedure_category("Διαπραγμάτευση χωρίς προηγούμενη δημοσίευση") == "NEGOTIATED_NO_NOTICE"
    assert procedure_category("Ανταγωνιστική διαδικασία με διαπραγμάτευση") == "NEGOTIATED"
    assert procedure_category("Συνοπτικός διαγωνισμός (αρ.117/αρ. 327)") == "SIMPLIFIED"
    assert procedure_category("Κλειστή διαδικασία") == "RESTRICTED"
    assert procedure_category("Διαδικασία άρθρου 128 του ν.4412/16") == "OTHER"
    assert procedure_category("OPEN") == "OPEN" and procedure_category(" ") is None


def test_likely_competitors_rank_by_wins_then_recency():
    from services.analytics.bid_signals import likely_competitors

    group = [award(1, A), award(5, B), award(9, A), award(10, C), award(12, B), award(3, A)]
    rivals = likely_competitors(group, buyer_winners={B})
    assert [r["supplier_id"] for r in rivals] == [A, B, C]
    assert (rivals[0]["wins"], rivals[0]["share_pct"], rivals[0]["won_at_buyer"]) == (3, 50.0, False)
    assert rivals[1]["won_at_buyer"] is True and rivals[1]["last_win"] == date(2026, 1, 13)


def test_repeat_direct_awards_and_buyer_signals():
    from services.analytics.bid_signals import TenderRecord, repeat_direct_awards

    direct, open_ = "Απευθείας ανάθεση", "Ανοιχτή διαδικασία"
    history = [award(i, s, procedure_type=p) for i, (s, p) in enumerate(
        [(A, direct), (A, direct), (A, direct), (B, direct), (C, open_), (A, open_)])]
    assert repeat_direct_awards(history) == (A, 3, 4, 1)
    tenders = [TenderRecord(uuid.uuid4(), direct, w, known, cancel) for w, known, cancel in
               [(10, True, False), (12, True, True), (8, True, False), (15, True, False), (11, True, False),
                (30, False, False)]]
    first = {(BUYER, A): date(2025, 1, 1), (BUYER, B): date(2026, 1, 4), (BUYER, C): date(2026, 1, 5)}
    signals, _, _ = build_signals(target={}, group=[], buyer_history=history, buyer_comparable=[],
                                  first_award_by_pair=first, names={A: "ACME ΑΕ"}, buyer_tenders=tenders)
    by_code = {signal.code: signal for signal in signals}
    assert "απευθείας ανάθεση 67%" in by_code["B-02"].explanation and "ACME ΑΕ (3 από 4" in by_code["B-02"].explanation
    assert by_code["B-02"].value["non_competitive_share_pct"] == 66.7
    assert (by_code["B-05"].value["cancelled"], by_code["B-05"].sample) == (1, 5)  # the unknown one is excluded
    assert by_code["B-06"].value["buyer_median_days"] == 11.5  # all six windows count
    assert by_code["B-07"].value["newcomer_wins"] == 2  # B and C won here for the first time
    short, _, _ = build_signals(target={}, group=[], buyer_history=history, buyer_comparable=[],
                                first_award_by_pair=first, names={}, buyer_tenders=tenders, history_months=2)
    assert next(s for s in short if s.code == "B-07").status == INSUFFICIENT_DATA


def test_money_shares_credit_single_winners_and_keep_consortium_value_unallocated():
    from services.analytics.bid_signals import euros, value_shares

    # Backlog acceptance: €100,000 eligible, €40,000 to A, €30,000 to B, €30,000 unallocated.
    items = [award(1, A, value_net=Decimal("40000")), award(2, B, value_net=Decimal("30000")),
             award(3, C, D, value_net=Decimal("30000")), award(4, E, value_net=None)]
    money = value_shares(items)
    assert (money.top_supplier, money.top_share_pct, money.unallocated_pct) == (A, 40.0, 30.0)
    assert euros(Decimal("1234567.4")) == "1.234.567 €"


def test_buyer_concentration_leads_with_money_not_counts():
    # Ten small awards to A, one large award to B: B gets the money.
    history = [award(i, A, value_net=Decimal("2000")) for i in range(10)] + [award(20, B, value_net=Decimal("500000"))]
    signals, _, _ = build_signals(target={}, group=[], buyer_history=history, buyer_comparable=[],
                                  first_award_by_pair={}, names={A: "Small ΟΕ", B: "Big ΑΕ"})
    b01 = next(signal for signal in signals if signal.code == "B-01")
    assert b01.explanation.startswith("Ο φορέας έδωσε το 96% της αξίας") and "Big ΑΕ: 500.000 €" in b01.explanation
    assert b01.value["top_supplier_name"] == "Small ΟΕ" and b01.value["value_top_supplier_name"] == "Big ΑΕ"


def test_regional_strength_ratings_and_reasons():
    from services.analytics.bid_signals import MODERATE, NONE, STRONG, WEAK, CompanyRegion, regional_strength

    local = CompanyRegion(A, declared_nuts="EL431", awards=10, awards_in_region=6)
    rating, reasons = regional_strength(local, tender_nuts="EL434", wins_at_buyer=1)
    assert rating == STRONG and "στην περιφέρεια του διαγωνισμού" in reasons[0] and "6 από 10" in reasons[1]
    # Registered in Athens but works mostly in Crete with a track record at this buyer.
    athens = CompanyRegion(B, declared_nuts="EL303", awards=10, awards_in_region=8)
    assert regional_strength(athens, tender_nuts="EL431", wins_at_buyer=2)[0] == STRONG
    assert regional_strength(athens, tender_nuts="EL431", wins_at_buyer=0)[0] == MODERATE
    visitor = CompanyRegion(C, declared_nuts="EL303", awards=20, awards_in_region=1)
    assert regional_strength(visitor, tender_nuts="EL431", wins_at_buyer=0)[0] == WEAK
    outsider = CompanyRegion(D, gemi_place="Αθηναίων, Αττικής", awards=5, awards_in_region=0)
    rating, reasons = regional_strength(outsider, tender_nuts="EL431", wins_at_buyer=0)
    assert rating == NONE and reasons[0] == "Έδρα στο ΓΕΜΗ: Αθηναίων, Αττικής"


def test_regional_strength_uses_own_website_offices_and_local_media():
    from services.analytics.bid_signals import MODERATE, NONE, STRONG, CompanyRegion, regional_strength

    # Registered in Athens, but its own site lists a Heraklion office (R-04).
    branch = CompanyRegion(A, declared_nuts="EL303", awards=10, awards_in_region=2, office_nuts=("EL303", "EL431"))
    rating, reasons = regional_strength(branch, tender_nuts="EL431", wins_at_buyer=1)
    assert rating == STRONG
    assert "Γραφείο στην περιφέρεια κατά τον ιστότοπό της (EL431)" in reasons
    assert regional_strength(branch, tender_nuts="EL431", wins_at_buyer=0)[0] == MODERATE
    # Covered twice by a Cretan publisher, no other local tie (R-05).
    covered = CompanyRegion(B, declared_nuts="EL303", awards=5, awards_in_region=0, media_in_region=2)
    rating, reasons = regional_strength(covered, tender_nuts="EL431", wins_at_buyer=0)
    assert rating == MODERATE and "Αναφορές σε τοπικά μέσα της περιφέρειας: 2" in reasons
    once = CompanyRegion(C, declared_nuts="EL303", awards=5, awards_in_region=0, media_in_region=1)
    assert regional_strength(once, tender_nuts="EL431", wins_at_buyer=0)[0] == NONE


def test_likely_competitors_carry_their_regional_rating():
    from services.analytics.bid_signals import CompanyRegion

    group = [award(i, s, buyer=uuid.uuid4()) for i, s in enumerate([A, A, B, C, D, E])]
    regions = {A: CompanyRegion(A, declared_nuts="EL431", website="https://acme.gr", awards=4, awards_in_region=3,
                                certifications=("ISO 9001",), website_verified=True, media_mentions=3, media_disputes=1)}
    signals, _, _ = build_signals(target={"nuts_code": "EL431"}, group=group, buyer_history=[award(50, A)],
                                  buyer_comparable=[], first_award_by_pair={}, names={A: "ACME ΑΕ"},
                                  competitor_regions=regions)
    top = next(s for s in signals if s.code == "W-06").value["competitors"][0]
    assert (top["supplier_name"], top["regional_rating"], top["website"]) == ("ACME ΑΕ", "STRONG", "https://acme.gr")
    assert top["certifications"] == ["ISO 9001"] and top["website_verified"] is True
    assert top["media"] == {"mentions": 3, "in_region": 0, "disputes": 1}


def test_award_level_allocations_credit_each_lot_winner():
    from services.analytics.bid_signals import value_shares

    # One process, three lots: A and B each win a lot alone, a consortium wins the third.
    lots = award(1, A, B, C, D, value_net=Decimal("100"),
                 allocations=((A, Decimal("50")), (B, Decimal("20"))))
    money = value_shares([lots])
    assert (money.top_supplier, money.top_value, money.unallocated) == (A, Decimal("50"), Decimal("30"))


def test_registered_gemi_base_counts_as_local():
    from services.analytics.bid_signals import STRONG, CompanyRegion, regional_strength

    heraklion = CompanyRegion(A, gemi_place="ΗΡΑΚΛΕΙΟΥ, ΗΡΑΚΛΕΙΟΥ", registered_nuts="EL431", awards=7, awards_in_region=4)
    rating, reasons = regional_strength(heraklion, tender_nuts="EL434", wins_at_buyer=0)
    assert rating == STRONG
    assert reasons[0] == "Έδρα στο ΓΕΜΗ: ΗΡΑΚΛΕΙΟΥ, ΗΡΑΚΛΕΙΟΥ, EL431 (στην περιφέρεια του διαγωνισμού)"
