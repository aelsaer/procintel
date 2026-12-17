from datetime import datetime, timezone

from services.product.bid_report import _report_lines, recommended_actions, render_bid_report_pdf


def test_actions_cover_requirements_certificates_deadline_and_decision():
    actions = recommended_actions(
        verdict="CONSIDER",
        missing_requirements=[{"title": "ISO 27001", "mandatory": True}],
        missing_certificates=[{"title": "Φορολογική ενημερότητα"}],
        deadline=datetime(2026, 8, 15, 12, 0, tzinfo=timezone.utc),
    )
    assert {action["type"] for action in actions} == {
        "REQUIREMENT",
        "CERTIFICATE",
        "DEADLINE",
        "DECISION",
    }
    assert actions[0]["priority"] == "URGENT"


def test_a_tender_to_skip_gets_no_homework():
    actions = recommended_actions(
        verdict="SKIP",
        missing_requirements=[{"title": "ISO 27001", "mandatory": True}],
        missing_certificates=[{"title": "Φορολογική ενημερότητα"}],
        deadline=datetime(2026, 8, 15, 12, 0, tzinfo=timezone.utc),
    )
    assert [action["type"] for action in actions] == ["DECISION"]


def test_go_with_partner_starts_with_finding_the_partner():
    actions = recommended_actions(
        verdict="GO_WITH_PARTNER", partner_for=["ISO 27001"], missing_requirements=[], missing_certificates=[],
        deadline=None,
    )
    assert actions[0]["type"] == "PARTNER"
    assert "ISO 27001" in actions[0]["label"]


REPORT = {
    "title": "Υπηρεσίες GIS",
    "verdict": {
        "verdict": "SKIP",
        "headline": "Κερδίζει συνεχώς ο ίδιος.",
        "certainty": "HIGH",
        "answers": [{"question": "Μπορώ να κερδίσω;", "answer": "Μάλλον όχι.", "tone": "BAD"}],
    },
    "evidence": [{"label": "26PROC000000001"}],
}


def test_pdf_lines_lead_with_the_verdict_and_its_reason():
    lines = _report_lines(REPORT)
    assert lines[2] == "ΟΧΙ: Κερδίζει συνεχώς ο ίδιος."
    assert "ΜΠΟΡΩ ΝΑ ΚΕΡΔΙΣΩ;" in lines


def test_pdf_renderer_always_returns_downloadable_pdf():
    payload = render_bid_report_pdf(REPORT)
    assert payload.startswith(b"%PDF-")
    assert payload.rstrip().endswith(b"%%EOF")
