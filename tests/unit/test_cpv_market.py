import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest

from services.analytics.bid_signals import AwardedProcess
from services.analytics.cpv_market import (
    MarketAward,
    buyer_table,
    leaderboard,
    market_insights,
    region_table,
    successions,
    validate_market_filters,
    value_hhi,
)

X, Y = uuid.uuid4(), uuid.uuid4()          # buyers
A, B, C = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()  # suppliers


def row(day, buyer, *suppliers, value=None, nuts="EL431", allocations=(), cpv="33141000"):
    return MarketAward(
        award=AwardedProcess(process_id=uuid.uuid4(), buyer_entity_id=buyer,
                             awarded_on=date(2026, 1, 1) + timedelta(days=day), supplier_ids=tuple(suppliers),
                             value_net=Decimal(value) if value is not None else None, allocations=allocations),
        nuts_code=nuts,
        cpv_code=cpv,
    )


def test_succession_counts_kept_and_taken_over_buyers():
    rows = [row(1, X, A), row(2, X, A), row(3, X, B), row(4, X, B),   # X: A kept once, B took over, B kept
            row(1, Y, C), row(5, Y, A),                               # Y: A took over from C
            row(6, Y, A, B)]                                          # multi-winner: not a succession
    result = successions(rows)
    # X: A→A kept, A→B taken over, B→B kept; Y: C→A taken over.
    assert (result["transitions"], result["kept"], result["retention_pct"]) == (4, 2, 50.0)
    assert result["takeovers"][(A, B)] == 1 and result["takeovers"][(C, A)] == 1
    assert result["per_buyer"][X] == (2, 1)


def test_leaderboard_ranks_by_credited_money_then_wins():
    rows = [row(1, X, A, value="10000"), row(2, X, A, value="10000"), row(3, Y, B, value="50000", nuts="EL303"),
            row(4, Y, A, C, value="90000", allocations=((C, Decimal("60000")),))]
    board = leaderboard(rows)
    assert [item["supplier_id"] for item in board] == [C, B, A]
    a = next(item for item in board if item["supplier_id"] == A)
    assert (a["wins"], a["value"], a["buyers"], a["regions"]) == (3, Decimal("20000"), 2, ["EL43"])
    assert value_hhi(rows) == pytest.approx(round(100 * (0.4615**2 + 0.3846**2 + 0.1538**2) * 100, 0), abs=5)


def test_buyer_and_region_tables():
    rows = [row(1, X, A, value="900"), row(2, X, A, value="100"), row(3, X, B, value="1000", nuts="EL303")]
    buyers = buyer_table(rows, successions(rows)["per_buyer"])
    assert buyers[0]["buyer_id"] == X and buyers[0]["top_supplier_id"] == A
    assert (buyers[0]["top_supplier_value_share_pct"], buyers[0]["retention_pct"]) == (50.0, 50.0)
    regions = {item["nuts2"]: item for item in region_table(rows)}
    assert regions["EL43"]["awards"] == 2 and regions["EL30"]["top_supplier_id"] == B


def test_filters_and_insights():
    assert validate_market_filters(" 3314 ", "el43") == ("3314", "EL43")
    for bad in [("33", "AT1"), ("3", None), ("33a4", None)]:
        with pytest.raises(ValueError):
            validate_market_filters(*bad)
    summary = {"allocated_value": Decimal("100"), "newcomer_rate_pct": None, "non_competitive_share_pct": 60.0}
    lines = market_insights(summary, {"transitions": 6, "kept": 3, "retention_pct": 50.0},
                            [{"value": Decimal("70")}, {"value": Decimal("20")}])
    assert lines[0].startswith("Όταν ο ίδιος φορέας ξαναγόρασε τον ίδιο κωδικό CPV") and "3 από 6" in lines[0]
    assert "90%" in lines[1] and "60%" in lines[2]


def test_succession_only_compares_the_same_item_at_the_same_buyer():
    rows = [row(1, X, A, cpv="33141000"), row(2, X, B, cpv="33141600"), row(3, X, A, cpv="33141000")]
    result = successions(rows)
    assert (result["transitions"], result["kept"]) == (1, 1)  # different CPVs are not a succession


def test_website_cleaning():
    from services.analytics.bid_signals import clean_website

    assert clean_website("www.medicare-hellas.gr (www.finance-medicare.gr)") == "https://www.medicare-hellas.gr"
    assert clean_website("https://www.medtronic.com/gr-el/index.html") == "https://www.medtronic.com/gr-el/index.html"
    assert clean_website("δεν υπάρχει") is None and clean_website(None) is None
