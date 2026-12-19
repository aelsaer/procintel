"""Reading participation terms: which pages the model sees and how its quotes are checked."""

from __future__ import annotations

import json
import uuid
from datetime import date

import httpx

from services.intelligence import requirement_reader
from services.intelligence.llm import LlmConfig
from services.intelligence.requirement_reader import Page, quote_found, read_requirements, select_pages

TERMS_PAGE = (
    "2.2.5 Τεχνική και επαγγελματική ικανότητα. Οι οικονομικοί φορείς πρέπει να έχουν εκτελέσει "
    "κατά τη διάρκεια των τελευταίων τριών ετών τουλάχιστον δύο (2) παρόμοιες συμβάσεις."
)


def pages(*texts: str, document: str = "d1") -> list[Page]:
    return [Page(document, number, text, "Διακήρυξη") for number, text in enumerate(texts, start=1)]


def test_the_first_pages_and_the_pages_with_terms_are_read_in_order() -> None:
    filler = "Τεχνικές προδιαγραφές του εξοπλισμού. " * 20
    found = select_pages(pages("Περιεχόμενα", "Συνοπτικά στοιχεία", filler, filler, TERMS_PAGE, "συνέχεια όρων", filler))
    assert [page.page_number for page in found] == [1, 2, 5, 6]


def test_the_budget_keeps_the_best_pages() -> None:
    long_terms = TERMS_PAGE + " κύκλο εργασιών " + "x" * 500
    found = select_pages(pages("α", "β", "γ", long_terms, "δ", TERMS_PAGE), budget=700)
    # Page 4 and the short page after it fit; the other page with terms does not.
    assert [page.page_number for page in found] == [1, 2, 4, 5]


def test_a_table_of_contents_does_not_use_the_budget() -> None:
    contents = "Περιεχόμενα\n" + "\n".join(
        f"2.2.{number} {heading} ................................ {20 + number}"
        for number, heading in enumerate(
            ("Κριτήρια ποιοτικής επιλογής", "Καταλληλότητα για την άσκηση", "Χρηματοοικονομική επάρκεια",
             "Τεχνική και επαγγελματική ικανότητα", "Πρότυπα διασφάλισης ποιότητας", "Εγγύηση συμμετοχής"),
            start=1,
        )
    )
    assert requirement_reader.is_contents_page(contents) and requirement_reader.page_score(contents) == 0
    assert not requirement_reader.is_contents_page(TERMS_PAGE)
    filler = "Τεχνικές προδιαγραφές. " * 20
    found = select_pages(pages("α", "β", contents, filler, TERMS_PAGE), budget=len(TERMS_PAGE) + 10)
    assert [page.page_number for page in found] == [1, 2, 5]


def test_the_page_after_comes_only_when_the_terms_run_on() -> None:
    filler = "Τεχνικές προδιαγραφές του εξοπλισμού. " * 40
    ends_early = TERMS_PAGE + " " + filler
    ends_with_terms = filler + " " + TERMS_PAGE
    found = select_pages(pages("α", "β", ends_early, filler, filler, ends_with_terms, filler))
    # Page 3's terms end long before the page does, so page 4 stays out; page 6 runs on to page 7.
    assert [page.page_number for page in found] == [1, 2, 3, 6, 7]


def test_quotes_are_checked_against_their_page() -> None:
    assert quote_found("τουλάχιστον δύο (2) παρόμοιες συμβάσεις", TERMS_PAGE) == "EXACT"
    # Line breaks, accents and case do not matter.
    assert quote_found("ΤΟΥΛΑΧΙΣΤΟΝ ΔΥΟ\n(2) ΠΑΡΟΜΟΙΕΣ", TERMS_PAGE) == "EXACT"
    assert quote_found("εκτελέσει τουλάχιστον δύο παρόμοιες συμβάσεις των τελευταίων ετών", TERMS_PAGE) == "CLOSE"
    assert quote_found("πιστοποίηση ISO 27001", TERMS_PAGE) == "MISSING"
    # A quote shortened with "..." counts when every piece is on the page.
    assert quote_found("Οι οικονομικοί φορείς πρέπει... τουλάχιστον δύο (2) παρόμοιες συμβάσεις", TERMS_PAGE) == "EXACT"
    assert quote_found("Οι οικονομικοί φορείς πρέπει… πέντε (5) συμβάσεις", TERMS_PAGE) != "EXACT"


async def test_the_answer_keeps_its_page_and_flags_quotes_that_are_not_there(monkeypatch) -> None:
    read = pages("Συνοπτικά στοιχεία: λήξη 15/01/2027 15:00", TERMS_PAGE, "Συνέχεια των όρων.")

    async def fake_pages(conn, process_id):
        return read

    async def fake_facts(conn, own_ids, *, today):
        return "Εταιρεία: ΔΟΚΙΜΗ ΙΚΕ"

    monkeypatch.setattr(requirement_reader, "load_pages", fake_pages)
    monkeypatch.setattr(requirement_reader, "company_facts", fake_facts)
    answer = {
        "deadline": "15/01/2027 15:00", "award_criterion": None, "lots": None, "joint_bids": None,
        "requirements": [
            {"kind": "EXPERIENCE", "requirement": "Δύο παρόμοιες συμβάσεις την τελευταία τριετία",
             "threshold": "2 συμβάσεις", "source": 2, "quote": "τουλάχιστον δύο (2) παρόμοιες συμβάσεις",
             "company_status": "UNKNOWN", "company_reason": "Επιβεβαιώστε δύο παρόμοια έργα."},
            {"kind": "CERTIFICATE", "requirement": "ISO 27001", "threshold": None, "source": 7,
             "quote": "ISO 27001", "company_status": "UNKNOWN", "company_reason": "Άγνωστο."},
            # The facts list only recent public contracts: no project there is not a failed term.
            {"kind": "EXPERIENCE", "requirement": "Δέκα έργα ασφάλειας", "threshold": "10 έργα", "source": 2,
             "quote": "παρόμοιες συμβάσεις", "company_status": "NOT_MET", "company_reason": "Δεν βρέθηκαν τέτοια έργα."},
            # The registry can rule a term out.
            {"kind": "REGISTRATION", "requirement": "Εγγραφή στο ΓΕΜΗ", "threshold": None, "source": 2,
             "quote": "Τεχνική και επαγγελματική ικανότητα", "company_status": "NOT_MET",
             "company_reason": "Η εταιρεία είναι λυμένη."},
            # A quote that runs over the page break into page 3.
            {"kind": "OTHER", "requirement": "Συνέχεια", "threshold": None, "source": 2,
             "quote": "παρόμοιες συμβάσεις. Συνέχεια των όρων", "company_status": "UNKNOWN", "company_reason": "-"},
        ],
    }
    sent: dict = {}

    def respond(request: httpx.Request) -> httpx.Response:
        sent.update(json.loads(request.content))
        return httpx.Response(200, json={
            "model": "test-model", "usage": {"input_tokens": 1200, "output_tokens": 300},
            "output": [{"content": [{"type": "output_text", "text": json.dumps(answer, ensure_ascii=False)}]}],
        })

    config = LlmConfig(api_key="k", model="test-model", endpoint="https://llm.test/v1/responses")
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        result = await read_requirements(
            None, client, process_id=uuid.uuid4(), title="Δοκιμή", own_ids=["x"], today=date(2026, 12, 19),
            config=config,
        )
    assert sent["store"] is False and sent["text"]["format"]["strict"] is True
    assert "[Σ2] έγγραφο «Διακήρυξη», σελίδα 2" in sent["input"] and "ΔΟΚΙΜΗ ΙΚΕ" in sent["input"]
    assert (result.status, result.deadline, result.input_tokens, result.output_tokens) == ("READ", "15/01/2027 15:00", 1200, 300)
    first, second, experience, registration, run_on = result.requirements
    assert (first.page_number, first.quote_found, first.requirement_type) == (2, "EXACT", "TECHNICAL")
    assert (second.page_number, second.quote_found) == (None, "MISSING")  # no excerpt 7
    assert (experience.company_status, experience.company_reason) == ("UNKNOWN", "Δεν βρέθηκαν τέτοια έργα.")
    assert registration.company_status == "NOT_MET"
    assert (run_on.page_number, run_on.quote_found) == (2, "EXACT")


async def test_without_documents_nothing_is_sent(monkeypatch) -> None:
    async def no_pages(conn, process_id):
        return []

    monkeypatch.setattr(requirement_reader, "load_pages", no_pages)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(500))) as client:
        result = await read_requirements(None, client, process_id=uuid.uuid4(), title=None, own_ids=[],
                                         today=date(2026, 12, 19))
    assert result.status == "NO_DOCUMENTS" and result.requirements == []


async def test_a_busy_model_is_asked_again() -> None:
    from services.intelligence.llm import generate_structured

    calls: list[int] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(503, json={"error": {"code": "server_is_overloaded"}})
        return httpx.Response(200, json={"model": "m", "usage": {"input_tokens": 1, "output_tokens": 1},
                                         "output": [{"content": [{"type": "output_text", "text": "{}"}]}]})

    config = LlmConfig(api_key="k", model="m", endpoint="https://llm.test/v1/responses")
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        answer = await generate_structured(client, instructions="i", input_text="x", schema_name="s", schema={},
                                           config=config, retry_delays=(0.0,))
    assert answer is not None and answer.text == "{}" and len(calls) == 2


async def test_a_model_that_stays_busy_fails() -> None:
    from services.intelligence.llm import generate_structured

    config = LlmConfig(api_key="k", model="m", endpoint="https://llm.test/v1/responses")
    transport = httpx.MockTransport(lambda request: httpx.Response(429, headers={"retry-after": "0"}))
    async with httpx.AsyncClient(transport=transport) as client:
        try:
            await generate_structured(client, instructions="i", input_text="x", schema_name="s", schema={},
                                      config=config, retry_delays=(0.0, 0.0))
        except httpx.HTTPStatusError as error:
            assert error.response.status_code == 429
        else:
            raise AssertionError("expected the last 429 to be raised")
