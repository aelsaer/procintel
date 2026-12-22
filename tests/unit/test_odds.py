"""The newcomer odds: how the score is built, calibrated and looked up."""

from __future__ import annotations

import json

import pytest

from services.analytics.odds import (
    CALIBRATION_PATH,
    calibrate,
    estimate,
    find_entry,
    in_words,
    load_calibration,
    odds_score,
    usable_months,
)


def entry(low: int, high: int, procedures: str = "COMPETITIVE") -> dict:
    return {
        "procedures": procedures, "min_history_months": low, "max_history_months": high,
        "bands": [{"below": 30.0, "newcomer_pct": 3.0, "tenders": 400},
                  {"below": 101.0, "newcomer_pct": 50.0, "tenders": 900}],
    }


def test_score_averages_group_and_buyer_and_drops_with_a_streak() -> None:
    assert odds_score(60, 40, 0) == 50
    assert odds_score(60, None, 0) == 60
    assert [odds_score(60, 40, wins) for wins in (1, 2, 3, 4, 9)] == [50, 40, 25, 17.5, 17.5]


def test_estimate_reads_the_band_and_refuses_without_a_fitting_calibration() -> None:
    def ask(months: int, procedures: str = "COMPETITIVE", group: float | None = 25.0):
        return estimate(group_newcomer_pct=group, buyer_newcomer_pct=25.0, streak=0, procedures=procedures,
                        history_months=months, entries=(entry(3, 4),))

    assert (ask(4).newcomer_pct, ask(4).tenders) == (3.0, 400)
    assert ask(5) is None       # deeper history: old suppliers stop looking new, so it must be redone
    assert ask(2) is None
    assert ask(4, "DIRECT") is None
    assert ask(4, group=None) is None


def test_the_deepest_calibration_wins_and_a_full_year_stays_valid() -> None:
    entries = (entry(3, 4), entry(12, 13))
    assert find_entry(entries, procedures="COMPETITIVE", history_months=4) is entries[0]
    assert find_entry(entries, procedures="COMPETITIVE", history_months=12) is entries[1]
    assert find_entry(entries, procedures="COMPETITIVE", history_months=40) is entries[1]


def test_growing_history_is_cut_to_what_was_calibrated() -> None:
    def months(loaded: int, *entries: dict) -> int:
        return usable_months(procedures="COMPETITIVE", history_months=loaded, entries=entries)

    assert [months(loaded, entry(3, 4)) for loaded in (2, 3, 4, 5, 17)] == [2, 3, 4, 4, 4]
    assert [months(loaded, entry(3, 4), entry(12, 13)) for loaded in (4, 11, 12, 40)] == [4, 4, 12, 40]
    assert months(9) == 9                                   # nothing calibrated: no estimate, nothing hidden
    assert months(9, entry(3, 4, "DIRECT")) == 9


def test_calibration_merges_thin_and_out_of_order_bands() -> None:
    samples = [(10.0, False)] * 5 + [(25.0, i < 3) for i in range(100)]       # 5 tenders are too few for a band
    samples += [(32.0, i < 20) for i in range(100)] + [(37.0, i < 10) for i in range(100)]  # 20% then 10%
    samples += [(80.0, i < 70) for i in range(100)]
    bands = calibrate(samples)
    assert [(band["below"], band["tenders"]) for band in bands] == [(30.0, 105), (40.0, 200), (101.0, 100)]
    shares = [band["newcomer_pct"] for band in bands]
    assert shares == sorted(shares) == [2.9, 15.0, 70.0]


def test_chances_are_worded_so_people_can_picture_them() -> None:
    assert in_words(0.4) == "σχεδόν κανέναν"
    assert in_words(3.1) == "περίπου 3 στους 100"
    assert in_words(11) == "περίπου 1 στους 10"
    assert in_words(25) == "περίπου 1 στους 4"
    assert in_words(50) == "περίπου τους μισούς"


def test_the_shipped_calibration_held_on_tenders_it_was_not_fitted_on() -> None:
    if not CALIBRATION_PATH.exists():
        pytest.skip("not calibrated yet")
    entries = load_calibration()
    assert entries == tuple(json.loads(CALIBRATION_PATH.read_text(encoding="utf-8"))["entries"])
    for item in entries:
        shares = [band["newcomer_pct"] for band in item["bands"]]
        assert shares == sorted(shares)
        assert item["bands"][-1]["below"] > 100
        for band in item["bands"]:
            if band["check_tenders"] >= 100:
                assert abs(band["newcomer_pct"] - band["check_newcomer_pct"]) <= 10


def test_a_first_purchase_reads_its_own_bands_when_the_calibration_has_them() -> None:
    split = {**entry(12, 18), "first_purchase_bands": [{"below": 101.0, "newcomer_pct": 54.0, "tenders": 150}],
             "bought_before_bands": [{"below": 101.0, "newcomer_pct": 2.0, "tenders": 1100}]}

    def ask(entries, first_purchase):
        return estimate(group_newcomer_pct=20.0, buyer_newcomer_pct=20.0, streak=0, procedures="COMPETITIVE",
                        history_months=14, entries=entries, first_purchase=first_purchase)

    found = ask((split,), True)
    assert (found.newcomer_pct, found.tenders, found.first_purchase) == (54.0, 150, True)
    assert (ask((split,), False).newcomer_pct, ask((split,), False).first_purchase) == (2.0, False)
    # A calibration from before the split has one set of bands for both.
    older = ask((entry(12, 18),), True)
    assert (older.newcomer_pct, older.first_purchase) == (3.0, False)
