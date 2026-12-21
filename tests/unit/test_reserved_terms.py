"""A term only one named company can meet makes "Can I bid?" a "probably not"."""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta, timezone

import httpx

from services.intelligence import requirement_reader
from services.intelligence.llm import LlmConfig
from services.intelligence.requirement_reader import SCHEMA, Page, checklist_items, read_requirements
from services.product.verdict import TenderFacts, decide

RIGHTS_PAGE = (
    "2.2.6 Ο προσφέρων πρέπει να είναι ο κάτοχος των πνευματικών δικαιωμάτων του λογισμικού ΔΗΜΟΣ-ERP "
    "που λειτουργεί σήμερα στον Δήμο, καθώς η σύμβαση αφορά την αναβάθμισή του."
)


def test_the_model_must_answer_the_new_field() -> None:
    item = SCHEMA["properties"]["requirements"]["items"]
    assert "reserved_to" in item["required"]
    assert item["properties"]["reserved_to"] == {"type": ["string", "null"]}


async def test_a_reserved_term_is_kept_only_with_its_quote_on_the_page(monkeypatch) -> None:
    async def fake_pages(conn, process_id):
        return [Page("d1", 1, "Συνοπτικά στοιχεία", "Διακήρυξη"), Page("d1", 2, RIGHTS_PAGE, "Διακήρυξη")]

    async def fake_facts(conn, own_ids, *, today, certificates=None):
        return "Εταιρεία: ΔΟΚΙΜΗ ΙΚΕ"

    monkeypatch.setattr(requirement_reader, "load_pages", fake_pages)
    monkeypatch.setattr(requirement_reader, "company_facts", fake_facts)
    answer = {
        "deadline": None, "award_criterion": None, "lots": None, "joint_bids": None,
        "participation_guarantee": None, "turnover": None,
        "requirements": [
            {"kind": "OTHER", "requirement": "Κάτοχος των δικαιωμάτων του ΔΗΜΟΣ-ERP", "threshold": None,
             "source": 2, "quote": "ο κάτοχος των πνευματικών δικαιωμάτων του λογισμικού ΔΗΜΟΣ-ERP",
             "company_status": "UNKNOWN", "company_reason": "Επιβεβαιώστε.", "reserved_to": "ΔΗΜΟΣ-ERP"},
            # A quote the page does not hold: the model may have imagined it.
            {"kind": "OTHER", "requirement": "Αποκλειστικός αντιπρόσωπος της Χ", "threshold": None,
             "source": 2, "quote": "αποκλειστικός αντιπρόσωπος της εταιρείας Χ στην Ελλάδα",
             "company_status": "UNKNOWN", "company_reason": "-", "reserved_to": "Χ"},
            {"kind": "TURNOVER", "requirement": "Κύκλος εργασιών", "threshold": None, "source": 2,
             "quote": "καθώς η σύμβαση αφορά", "company_status": "UNKNOWN", "company_reason": "-",
             "reserved_to": "  "},
        ],
    }

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "model": "test-model", "usage": {"input_tokens": 10, "output_tokens": 5},
            "output": [{"content": [{"type": "output_text", "text": json.dumps(answer, ensure_ascii=False)}]}],
        })

    config = LlmConfig(api_key="k", model="test-model", endpoint="https://llm.test/v1/responses")
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        result = await read_requirements(None, client, process_id=uuid.uuid4(), title="Αναβάθμιση ERP",
                                         own_ids=["x"], today=date(2026, 12, 20), config=config)
    rights, imagined, turnover = result.requirements
    assert (rights.quote_found, rights.reserved_to) == ("EXACT", "ΔΗΜΟΣ-ERP")
    assert (imagined.quote_found, imagined.reserved_to) == ("MISSING", None)
    assert turnover.reserved_to is None
    items = checklist_items(result.as_dict())
    assert [item["reserved_to"] for item in items] == ["ΔΗΜΟΣ-ERP", None, None]


NOW = datetime(2026, 12, 20, 10, tzinfo=timezone.utc)


def _facts(status: str) -> TenderFacts:
    return TenderFacts(
        now=NOW, deadline=NOW + timedelta(days=20), field_match=True,
        requirements=({
            "id": "ai-0", "kind": "OTHER", "requirement_type": "ELIGIBILITY", "title": "Κάτοχος δικαιωμάτων",
            "status": status, "mandatory": True, "source_excerpt": "ο κάτοχος των πνευματικών δικαιωμάτων του "
            "λογισμικού ΔΗΜΟΣ-ERP", "source": "AI_READING", "reserved_to": "ΔΗΜΟΣ-ERP",
        },),
    )


def test_a_term_reserved_to_another_company_is_a_probably_not() -> None:
    verdict = decide(_facts("UNREVIEWED"), None)
    assert (verdict.verdict, verdict.decided_by, verdict.certainty) == ("SKIP", "RESERVED_TO_ONE", "MEDIUM")
    assert verdict.headline.startswith("Μάλλον όχι: ένας όρος ταιριάζει μόνο σε «ΔΗΜΟΣ-ERP»")
    assert verdict.headline.endswith("εκτός αν είστε εσείς ή συνεργάτης τους.")
    can_bid = next(answer for answer in verdict.answers if answer.key == "can_bid")
    assert can_bid.tone == "BAD" and can_bid.answer.startswith("Μάλλον όχι")


def test_the_holder_itself_is_not_held_back() -> None:
    verdict = decide(_facts("MET"), None)
    assert verdict.decided_by != "RESERVED_TO_ONE"
    can_bid = next(answer for answer in verdict.answers if answer.key == "can_bid")
    assert "Μάλλον όχι" not in can_bid.answer
