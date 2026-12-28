from services.intelligence.tender_brief import (
    khmdhs_attachment_url,
    links_for_display_identifier,
    official_links,
)


def test_khmdhs_notice_links_are_provider_owned_and_stable():
    official_url, document_url = links_for_display_identifier("ADAM", "26PROC019308569")

    assert official_url == (
        "https://cerpp.eprocurement.gov.gr/upgkimdis/unprotected/"
        "home.xhtml?referenceNumber=26PROC019308569"
    )
    assert document_url == (
        "https://cerpp.eprocurement.gov.gr/khmdhs-opendata/"
        "notice/attachment/26PROC019308569"
    )


def test_khmdhs_resource_is_derived_for_every_adam_family():
    expected = {
        "25REQ000000001": "request",
        "25PROC000000001": "notice",
        "25AWRD000000001": "auction",
        "25SYMV000000001": "contract",
        "25PAY000000001": "payment",
    }
    for adam, resource in expected.items():
        _, document_url = links_for_display_identifier("ADAM", adam)
        assert document_url == khmdhs_attachment_url(resource, adam)


def test_diavgeia_and_ted_links_point_to_official_record_and_pdf():
    assert official_links(
        source_system="DIAVGEIA",
        resource_type="decision",
        identifier_scheme="ADA",
        identifier="6ΑΒΓ-123",
    ) == (
        "https://diavgeia.gov.gr/decision/view/6%CE%91%CE%92%CE%93-123",
        "https://diavgeia.gov.gr/doc/6%CE%91%CE%92%CE%93-123",
    )
    assert official_links(
        source_system="TED",
        resource_type="notice",
        identifier_scheme="TED_NOTICE_ID",
        identifier="123456-2026",
    ) == (
        "https://ted.europa.eu/en/notice/-/detail/123456-2026",
        "https://ted.europa.eu/en/notice/123456-2026/pdf",
    )


def test_money_is_shown_with_the_euro_sign():
    from services.intelligence.tender_brief import _format_money

    assert _format_money(35712, "EUR") == "35.712,00 €"
    assert _format_money(35712, None) == "35.712,00 €"
    assert _format_money(1000, "USD") == "1.000,00 USD"
    assert _format_money(None, "EUR") is None


def test_place_of_performance_shows_a_region_name_instead_of_a_nuts_code():
    from services.geospatial.nuts_names import nuts_name
    from services.intelligence.tender_brief import _build_summary

    assert nuts_name("EL3") == "Αττική"
    assert nuts_name("el522") == "Θεσσαλονίκη"
    assert nuts_name("GR43") == "Κρήτη"
    assert nuts_name("DE1") is None and nuts_name(None) is None

    primary = {
        "id": "act", "title": "Υπηρεσίες", "act_type": "NOTICE", "source_details": {}, "amount_net": None,
        "amount_gross": None, "currency": "EUR", "submission_deadline": None, "procedure_type": None,
    }
    summary = _build_summary(
        primary=primary, buyer_name=None, fallback_title=None, cpv_codes=[],
        locations=[{"nuts_code": "EL3"}, {"nuts_code": "EL522"}, {"nuts_code": "XX9"}], document_items=[],
    )
    place = next(point for point in summary["key_points"] if point["label"] == "Τόπος εκτέλεσης")
    assert place["value"] == "Αττική, Θεσσαλονίκη, XX9"


def test_tender_deadline_uses_athens_time_in_winter_and_summer():
    from datetime import date, datetime, timezone
    from services.intelligence.tender_brief import _format_date

    assert _format_date(datetime(2026, 12, 4, 22, 40, tzinfo=timezone.utc)) == "05/12/2026 00:40 ώρα Ελλάδας"
    assert _format_date(datetime(2026, 7, 4, 10, 5, tzinfo=timezone.utc)) == "04/07/2026 13:05 ώρα Ελλάδας"
    assert _format_date(date(2026, 12, 4)) == "04/12/2026"
