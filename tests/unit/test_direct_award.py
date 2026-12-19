"""Which requests for funds count as likely direct awards."""

from __future__ import annotations

from decimal import Decimal

from services.analytics.direct_award import amount_band, direct_bands, likely_direct_award

CALIBRATION = {"bands": {
    "2500-5000": {"signed": 9748, "direct_pct": 91.7, "days_p75": 31},
    "30000-60000": {"signed": 2641, "direct_pct": 85.6, "days_p75": 47},
    "60000-140000": {"signed": 853, "direct_pct": 48.9, "days_p75": 57},
    "140000+": {"signed": 400, "direct_pct": 95.0, "days_p75": 40},
}}


def test_amount_bands_follow_the_net_edges() -> None:
    assert amount_band(None) is None
    assert amount_band(Decimal("2499.99")) is None  # too small to be published, so never measured
    assert amount_band(2500) == "2500-5000"
    assert amount_band(Decimal("59999")) == "30000-60000"
    assert amount_band(60000) == "60000-140000"
    assert amount_band(5_000_000) == "140000+"


def test_only_bands_where_direct_award_is_the_rule_and_well_measured_count() -> None:
    assert sorted(direct_bands(CALIBRATION)) == ["2500-5000", "30000-60000"]  # 140000+ has too few contracts


def test_likely_direct_award_carries_the_band_numbers() -> None:
    numbers = likely_direct_award(Decimal("4000"), CALIBRATION)
    assert numbers == {"band": "2500-5000", "signed": 9748, "direct_pct": 91.7, "days_p75": 31}
    assert likely_direct_award(Decimal("80000"), CALIBRATION) is None
    assert likely_direct_award(None, CALIBRATION) is None
