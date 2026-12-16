import json
from decimal import Decimal
from pathlib import Path

import pytest

from services.ingestion.connectors.khmdhs.normalize import normalize_khmdhs_record

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "khmdhs"


def _first_record(filename: str) -> dict:
    body = json.loads((FIXTURES_DIR / filename).read_text(encoding="utf-8"))
    return body["data"][0]


@pytest.mark.parametrize(
    "resource,filename,expected_act_type",
    [
        ("request", "request_sample.json", "REQUEST"),
        ("notice", "notice_sample.json", "NOTICE"),
        ("auction", "auction_sample.json", "AWARD"),
        ("contract", "contract_sample.json", "CONTRACT"),
        ("payment", "payment_sample.json", "PAYMENT"),
    ],
)
def test_each_resource_maps_to_its_act_type(resource, filename, expected_act_type):
    record = _first_record(filename)
    normalized = normalize_khmdhs_record(record, resource=resource)
    assert normalized.act_type == expected_act_type
    assert normalized.buyer is not None
    assert normalized.buyer.afm_checksum_valid is True


def test_auction_resource_captures_awardee_as_contractor():
    record = _first_record("auction_sample.json")
    normalized = normalize_khmdhs_record(record, resource="auction")
    assert normalized.contractor is not None
    assert normalized.contractor.afm_normalized == "090000045"


def test_payment_resource_uses_extra_fallback_date_and_amount_keys():
    record = _first_record("payment_sample.json")
    normalized = normalize_khmdhs_record(record, resource="payment")
    assert normalized.submission_date is not None
    assert normalized.submission_date.isoformat() == "2025-02-01"
    assert normalized.amount_gross == Decimal("9672.00")


def test_unknown_resource_is_rejected():
    with pytest.raises(ValueError):
        normalize_khmdhs_record({"referenceNumber": "X"}, resource="not-a-resource")


def test_framework_fields_are_preserved_from_khmdhs_contract():
    normalized = normalize_khmdhs_record(
        {
            "referenceNumber": "26SYMV019620005",
            "title": "Συμφωνία Πλαίσιο προμήθειας εξοπλισμού",
            "submissionDate": "2026-08-12T11:59:56.796",
            "contractSignedDate": "2026-08-12",
            "endDate": "2028-12-31",
            "contractBudget": 4_430_017.96,
            "centralizedMarkets": [
                {"centralizedMarket": {"key": "1", "value": "Συμφωνία-πλαίσιο"}}
            ],
            "assignedContract": {"key": "2", "value": "Όχι"},
        },
        resource="contract",
    )

    assert normalized.agreement_type == "FRAMEWORK_AGREEMENT"
    assert normalized.start_date.isoformat() == "2026-08-12"
    assert normalized.framework_ceiling_amount == Decimal("4430017.96")
    assert normalized.source_details["centralized_markets"] == ["Συμφωνία-πλαίσιο"]
    assert normalized.source_details["assigned_contract"] == "Όχι"


def test_duplicate_cpv_codes_are_collapsed_before_canonical_insert():
    normalized = normalize_khmdhs_record(
        {
            "referenceNumber": "26SYMV019542829",
            "objectDetailsList": [
                {"cpvs": ["71356300-1", "71356300-1", "71350000-6"]},
                {"cpvs": ["71356300-1"]},
            ],
        },
        resource="contract",
    )

    assert normalized.cpv_codes == ["71356300-1", "71350000-6"]


def test_notice_preserves_real_provider_summary_fields():
    normalized = normalize_khmdhs_record(
        {
            "referenceNumber": "26PROC019308569",
            "title": "Διακήρυξη εξοπλισμού",
            "publishedDate": "2026-06-24",
            "finalSubmissionDate": "2026-07-10T13:00:00+03:00",
            "typeOfProcedure": "Ανοιχτή διαδικασία",
            "criteriaCode": "Βάσει τιμής",
            "biddingWebsite": "https://example.test/tender",
            "objectDetails": [
                {
                    "shortDescription": "Πομποί και παρελκόμενα",
                    "cpv": [{"code": "38290000"}],
                    "cost": 15700,
                    "quantity": 14,
                    "unit": "τεμάχια",
                }
            ],
        },
        resource="notice",
    )

    assert normalized.publication_date.isoformat() == "2026-06-24"
    assert normalized.submission_deadline.isoformat() == "2026-07-10T13:00:00+03:00"
    assert normalized.procedure_type == "Ανοιχτή διαδικασία"
    assert normalized.source_details["award_criterion"] == "Βάσει τιμής"
    assert normalized.source_details["bidding_website"] == "https://example.test/tender"
    assert normalized.source_details["object_details"][0]["short_description"] == "Πομποί και παρελκόμενα"


def test_live_contract_shape_preserves_all_consortium_members_and_dates():
    normalized = normalize_khmdhs_record(
        {
            "referenceNumber": "26SYMV019498766",
            "contractSignedDate": "2026-01-12",
            "endDate": "2027-01-11",
            "totalCostWithoutVAT": 3000,
            "totalCostWithVAT": 3720,
            "contractingDataDetails": {
                "contractingMembersDataList": [
                    {"name": "Supplier A", "vatNumber": "090000045"},
                    {"name": "Supplier B", "vatNumber": "094019245"},
                ]
            },
            "objectDetailsList": [
                {
                    "city": "ΧΑΙΔΑΡΙ",
                    "postalCode": "12461",
                    "costWithoutVAT": 3000,
                }
            ],
            "decisionRelatedAda": ["ΨΔΟΞ46904Ζ-ΕΕΡ", "621Φ4690ΒΚ-ΞΓΓ"],
            "diavgeiaADA": "ΡΞΛ66-1Δ9",
        },
        resource="contract",
    )

    assert normalized.publication_date.isoformat() == "2026-01-12"
    assert normalized.end_date.isoformat() == "2027-01-11"
    assert normalized.vat_amount == Decimal("720")
    assert [party.afm_normalized for party in normalized.contractors] == [
        "090000045",
        "094019245",
    ]
    assert normalized.contractor == normalized.contractors[0]
    assert normalized.related_ada == ["ΨΔΟΞ46904Ζ-ΕΕΡ", "621Φ4690ΒΚ-ΞΓΓ", "ΡΞΛ66-1Δ9"]
    assert normalized.source_details["city"] == "ΧΑΙΔΑΡΙ"
    assert normalized.source_details["postal_code"] == "12461"


def test_live_payment_shape_maps_payee_location_and_official_reference():
    normalized = normalize_khmdhs_record(
        {
            "referenceNumber": "26PAY019497778",
            "signedDate": "2026-04-22T00:00:00",
            "totalCostWithoutVAT": 5200,
            "totalCostWithVAT": 6448,
            "paymentRelatedAda": "Ψ123-ABC",
            "objectDetails": [
                {
                    "name": "Payment Supplier",
                    "vatNo": "090000045",
                    "city": "ΔΡΑΜΑ",
                    "postalCode": "66100",
                    "costWithoutVAT": 5200,
                }
            ],
        },
        resource="payment",
    )

    assert normalized.submission_date.isoformat() == "2026-04-22"
    assert normalized.contractor.afm_normalized == "090000045"
    assert normalized.contractors == [normalized.contractor]
    assert normalized.related_ada == ["Ψ123-ABC"]
    assert normalized.source_details["city"] == "ΔΡΑΜΑ"
    assert normalized.source_details["postal_code"] == "66100"


def test_related_ada_reads_every_shape_seen_in_live_records():
    # Shapes taken from live ΚΗΜΔΗΣ payloads (30 November 2026).
    payment = {**_first_record("payment_sample.json"), "ada": "ΨΗΣΘ4690ΩΝ-8ΔΓ",
               "paymentCommitmentCode": "688/26 ΑΔΑ:97ΩΦΩΕΩ-1ΓΠ"}
    contract = {**{k: v for k, v in _first_record("contract_sample.json").items() if k != "contractRelatedAda"},
                "contractRelatedADA": {"number1": None, "number2": None, "number3": "ΡΞΛ66-1Δ9"},
                "decisionRelatedAda": None, "diavgeiaADA": None}
    payment_adas = normalize_khmdhs_record(payment, resource="payment").related_ada
    assert {"ΨΗΣΘ4690ΩΝ-8ΔΓ", "97ΩΦΩΕΩ-1ΓΠ"} <= set(payment_adas)
    assert all("/" not in ada and " " not in ada for ada in payment_adas)
    assert "ΡΞΛ66-1Δ9" in normalize_khmdhs_record(contract, resource="contract").related_ada


def test_contract_keeps_the_number_of_bids():
    record = {**_first_record("contract_sample.json"), "maxBidsSubmitted": 5, "bidsSubmitted": "2"}
    details = normalize_khmdhs_record(record, resource="contract").source_details
    assert (details["max_bids_submitted"], details["bids_submitted"]) == (5, 2)
    blank = normalize_khmdhs_record({**record, "maxBidsSubmitted": None, "bidsSubmitted": "n/a"}, resource="contract")
    assert (blank.source_details["max_bids_submitted"], blank.source_details["bids_submitted"]) == (None, None)


def test_cancellation_flag_is_kept_only_when_the_source_states_it():
    record = {**_first_record("notice_sample.json"), "cancelled": True, "cancellationDate": "2026-09-01",
              "cancellationType": {"key": "1", "value": "Ματαίωση"}, "cancellationReason": "Άγονος"}
    details = normalize_khmdhs_record(record, resource="notice").source_details
    assert (details["cancelled"], details["cancellation_type"]) == (True, "Ματαίωση")
    unknown = normalize_khmdhs_record({**record, "cancelled": None}, resource="notice").source_details
    assert "cancelled" not in unknown


def test_award_members_keep_their_declared_location():
    record = {**_first_record("auction_sample.json"), "contractingDataDetails": {"contractingMembersDataList": [{
        "vatNumber": "094014201", "name": "ACME ΑΕ",
        "nutsCode": {"key": "EL303", "value": "Κεντρικός Τομέας Αθηνών"},
        "installationCountry": {"key": "GR", "value": "Ελλάδα"}}]}}
    contractors = normalize_khmdhs_record(record, resource="auction").contractors
    member = next(c for c in contractors if c.afm_normalized == "094014201")
    assert (member.nuts_code, member.country_code) == ("EL303", "GR")
