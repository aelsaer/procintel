from datetime import date

from services.analytics.coming_up import (
    MAX_TERM_DAYS,
    WINDOWS,
    contract_kind,
    load_calibration,
    term_band,
    timed_groups,
)


def test_only_groups_whose_anniversary_beats_both_comparisons_are_shown():
    calibration = {"kinds": {
        "SERVICES/YEAR": {"contracts": 7780, "year_pct": 44.1, "before_pct": 20.6, "half_pct": 16.9},
        "SUPPLIES/YEAR": {"contracts": 6203, "year_pct": 51.4, "before_pct": 47.7, "half_pct": 43.3},
        "STUDIES/YEAR": {"contracts": 73, "year_pct": 60.0, "before_pct": 10.0, "half_pct": 10.0},
        "WORKS/YEAR": {"contracts": 900, "year_pct": 30.0, "before_pct": 0.0, "half_pct": 0.0},
    }}

    assert set(timed_groups(calibration)) == {"SERVICES/YEAR"}
    assert timed_groups({}) == {}


def test_shipped_calibration_shows_yearly_services():
    assert "SERVICES/YEAR" in timed_groups(load_calibration())


def test_term_band_and_kind():
    signed = date(2025, 9, 1)

    assert term_band(signed, None) == "UNKNOWN"
    assert term_band(signed, date(2025, 8, 1)) == "UNKNOWN"
    assert term_band(signed, date(2025, 11, 1)) == "SHORT"
    assert term_band(signed, date(2026, 3, 1)) == "MONTHS"
    assert term_band(signed, date(2026, 8, 31)) == "YEAR"
    assert contract_kind("Τεχνικές ή λοιπές συναφείς υπηρεσίες") == contract_kind("Υπηρεσίες") == "SERVICES"
    assert contract_kind(None) == "OTHER"


def test_windows_do_not_overlap_and_longer_terms_are_left_out():
    (half_low, half_high), (before_low, before_high), (year_low, year_high) = (
        WINDOWS["half"], WINDOWS["before"], WINDOWS["year"],
    )

    assert half_high < before_low and before_high < year_low
    assert year_high - year_low == half_high - half_low
    assert MAX_TERM_DAYS > year_high
