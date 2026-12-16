from datetime import date, timedelta
from decimal import Decimal

from services.intelligence.frameworks import (
    classify_agreement_type,
    framework_payload_paths,
    framework_relevance_score,
    framework_window_status,
)


def test_framework_payload_paths_support_historical_raw_prefix(tmp_path):
    raw_root = tmp_path / "raw"
    expected = raw_root / "khmdhs" / "notice" / "record.json"

    paths = framework_payload_paths("raw/khmdhs/notice/record.json", raw_root)

    assert expected.resolve() in paths


def test_framework_window_status_distinguishes_reopening_and_expired():
    today = date(2026, 7, 31)
    assert framework_window_status(today - timedelta(days=1), today=today) == "EXPIRED"
    assert framework_window_status(today + timedelta(days=90), today=today) == "REOPENING"
    assert framework_window_status(today + timedelta(days=365), today=today) == "ACTIVE"
    assert framework_window_status(None, today=today) == "UNKNOWN"


def test_relevance_rewards_exact_market_fit_and_realized_spend():
    strong = framework_relevance_score(
        cpv_codes=["77312000"],
        profile_cpv_prefixes=["77312000"],
        realized_spend=Decimal("800000"),
        ceiling_amount=Decimal("1000000"),
        status="REOPENING",
    )
    weak = framework_relevance_score(
        cpv_codes=["72000000"],
        profile_cpv_prefixes=["77312000"],
        realized_spend=0,
        ceiling_amount=Decimal("1000000"),
        status="EXPIRED",
    )
    assert strong > 90
    assert weak < 10


def test_unscoped_profile_can_still_rank_route_to_market_activity():
    score = framework_relevance_score(
        cpv_codes=["72000000"],
        profile_cpv_prefixes=[],
        realized_spend=250,
        ceiling_amount=1000,
        status="ACTIVE",
    )
    assert score > 75


def test_framework_classification_uses_authoritative_khmdhs_market_field():
    raw = {
        "title": "Προμήθεια εξοπλισμού",
        "centralizedMarkets": [
            {"centralizedMarket": {"key": "1", "value": "Συμφωνία-πλαίσιο"}}
        ],
        "assignedContract": {"key": "2", "value": "Όχι"},
    }
    assert classify_agreement_type(raw) == "FRAMEWORK_AGREEMENT"


def test_framework_classification_keeps_call_offs_distinct():
    raw = {
        "title": "2η εκτελεστική σύμβαση της συμφωνίας-πλαίσιο",
        "centralizedMarkets": [
            {"centralizedMarket": {"key": "1", "value": "Συμφωνία-πλαίσιο"}}
        ],
        "assignedContract": {"key": "1", "value": "Ναι"},
    }
    assert classify_agreement_type(raw) == "CALL_OFF"


def test_framework_classification_never_promotes_payment_to_parent():
    raw = {
        "centralizedMarkets": [
            {"centralizedMarket": {"key": "1", "value": "Συμφωνία-πλαίσιο"}}
        ],
        "assignedContract": {"key": "2", "value": "Όχι"},
    }

    assert classify_agreement_type(raw, act_type="PAYMENT") == "CALL_OFF"


def test_framework_classification_rejects_generic_in_the_context_of_wording():
    assert classify_agreement_type(
        {}, title="Υπηρεσίες βίντεο στο πλαίσιο συμμετοχής σε έκθεση"
    ) == "STANDARD"


def test_framework_classification_understands_ted_technique_fields():
    raw = {
        "title": "Public transport services",
        "framework-agreement": "fa-w-rc",
        "techniques": "Framework agreement",
    }
    assert classify_agreement_type(raw) == "FRAMEWORK_AGREEMENT"
