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


def test_the_certificates_the_company_entered_are_in_its_facts() -> None:
    lines = requirement_reader._certificate_lines(
        [{"title": "ISO 9001:2015", "certificate_type": "ISO", "expires_at": date(2027, 5, 1)},
         {"title": "ISO 27001", "certificate_type": "ISO", "expires_at": date(2026, 1, 1)}],
        date(2026, 12, 19),
    )
    assert lines == ["Πιστοποιήσεις που έχει καταχωρίσει η εταιρεία (σε ισχύ):",
                     "- ISO 9001:2015 (ISO), λήγει 01/05/2027"]  # the expired one is left out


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

    async def fake_facts(conn, own_ids, *, today, certificates=None):
        return "Εταιρεία: ΔΟΚΙΜΗ ΙΚΕ"

    monkeypatch.setattr(requirement_reader, "load_pages", fake_pages)
    monkeypatch.setattr(requirement_reader, "company_facts", fake_facts)
    answer = {
        "deadline": "15/01/2027 15:00", "award_criterion": None, "lots": None, "joint_bids": None,
        "participation_guarantee": "2% της εκτιμώμενης αξίας", "turnover": None,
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
    assert (result.participation_guarantee, result.turnover) == ("2% της εκτιμώμενης αξίας", None)
    assert result.documents_key == "d1:3"
    first, second, experience, registration, run_on = result.requirements
    assert (first.page_number, first.quote_found, first.requirement_type) == (2, "EXACT", "TECHNICAL")
    assert first.document_title == "Διακήρυξη"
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


def test_read_terms_become_short_checklist_titles() -> None:
    from services.intelligence.requirement_reader import checklist_items, short_title, to_confirm

    assert short_title({"kind": "CERTIFICATE", "requirement": "Να διαθέτει ISO/IEC 27001:2022 σε ισχύ.",
                        "threshold": None}) == "ISO/IEC 27001:2022"
    assert short_title({"kind": "TURNOVER", "requirement": "Κύκλος", "threshold": "≥ 1.000.000 €"}) == (
        "Κύκλος εργασιών: ≥ 1.000.000 €")
    long = short_title({"kind": "OTHER", "requirement": "λ" * 300, "threshold": None})
    assert len(long) == 140 and long.endswith("…")
    named = to_confirm([{"kind": "OTHER", "title": long, "status": "UNREVIEWED", "source": "AI_READING"}])
    assert len(named[0]) == 90 and named[0].endswith("λ…")
    words = to_confirm([{"kind": "OTHER", "status": "UNREVIEWED", "source": "AI_READING",
                         "title": "Ο προσφέρων πρέπει να βεβαιώσει ότι είναι η αποκλειστική κατασκευάστρια/"
                                  "δημιουργός και νόμιμη δικαιούχος του λογισμικού."}])
    assert words == ["Ο προσφέρων πρέπει να βεβαιώσει ότι είναι η αποκλειστική κατασκευάστρια/δημιουργός και…"]
    items = checklist_items({"requirements": [
        {"kind": "STAFF", "requirement": "Ομάδα", "threshold": "PM 10 έτη", "company_status": "UNKNOWN",
         "document_id": "d1", "page_number": 4, "quote": "Υπεύθυνος έργου"},
        {"kind": "REGISTRATION", "requirement": "ΓΕΜΗ", "threshold": None, "company_status": "MET",
         "document_id": "d", "page_number": 2, "quote": "ΓΕΜΗ", "quote_found": "EXACT"},
        {"kind": "EXPERIENCE", "requirement": "Δύο έργα", "threshold": "2 έργα", "company_status": "NOT_MET"},
    ]})
    assert [(item["requirement_type"], item["status"]) for item in items] == [
        ("TECHNICAL", "UNREVIEWED"), ("ELIGIBILITY", "MET"), ("TECHNICAL", "UNREVIEWED")]
    assert (items[0]["evidence_page"], items[0]["source_excerpt"]) == (4, "Υπεύθυνος έργου")
    # Experience before the team; what is already met is not asked again.
    assert to_confirm(items) == ["Εμπειρία: 2 έργα", "Ομάδα έργου: PM 10 έτη"]
    # A named standard goes before a long certificate term read as a sentence.
    certificates = [{"kind": "CERTIFICATE", "status": "UNREVIEWED", "source": "AI_READING", "title": title}
                    for title in ("Πιστοποιημένη επαγγελματική μεθοδολογία για τη διασφάλιση της ποιότητας",
                                  "ISO 9001:2015")]
    assert to_confirm(certificates)[0] == "ISO 9001:2015"


LOTS_PAGE = ("Ο διαγωνισμός χωρίζεται σε δύο τμήματα. Τμήμα 1: Λογισμικό, εκτιμώμενη αξία 30.000,00 € "
             "χωρίς ΦΠΑ. Τμήμα 2: Υποστήριξη, εκτιμώμενη αξία 10.000,00 € χωρίς ΦΠΑ. "
             "Προσφορές για ένα ή περισσότερα τμήματα, έως δύο.")
LOT_TERMS_PAGE = ("Ελάχιστος ετήσιος κύκλος εργασιών ανά τμήμα: Τμήμα 1 60.000 €, Τμήμα 2 20.000 €. "
                  "Τουλάχιστον δύο (2) παρόμοιες συμβάσεις.")


async def _read(monkeypatch, answer: dict, *texts: str):
    read = pages(*texts)

    async def fake_pages(conn, process_id):
        return read

    async def fake_facts(conn, own_ids, *, today, certificates=None):
        return "Εταιρεία: ΔΟΚΙΜΗ ΙΚΕ"

    monkeypatch.setattr(requirement_reader, "load_pages", fake_pages)
    monkeypatch.setattr(requirement_reader, "company_facts", fake_facts)

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "model": "test-model", "usage": {"input_tokens": 10, "output_tokens": 10},
            "output": [{"content": [{"type": "output_text", "text": json.dumps(answer, ensure_ascii=False)}]}],
        })

    config = LlmConfig(api_key="k", model="test-model", endpoint="https://llm.test/v1/responses")
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        return await read_requirements(None, client, process_id=uuid.uuid4(), title="Δοκιμή", own_ids=["x"],
                                       today=date(2026, 12, 19), config=config)


def _lot_answer(lot_list: list, max_lots=2) -> dict:
    return {
        "deadline": None, "award_criterion": None, "lots": "2 τμήματα", "lot_list": lot_list, "max_lots": max_lots,
        "joint_bids": None, "participation_guarantee": None, "turnover": None,
        "requirements": [
            {"kind": "TURNOVER", "requirement": "Κύκλος εργασιών ανά τμήμα", "threshold": None, "source": 2,
             "quote": "Ελάχιστος ετήσιος κύκλος εργασιών ανά τμήμα", "company_status": "UNKNOWN",
             "company_reason": "-", "reserved_to": None, "lots": [], "lot_rule": "PER_LOT",
             # 25.000 is not on the page: left out.
             "lot_amounts": [{"lot": "1", "amount": 60000}, {"lot": "2", "amount": 25000}]},
            # Only money terms follow the lots chosen.
            {"kind": "EXPERIENCE", "requirement": "Δύο συμβάσεις", "threshold": None, "source": 2,
             "quote": "Τουλάχιστον δύο (2) παρόμοιες συμβάσεις", "company_status": "UNKNOWN",
             "company_reason": "-", "reserved_to": None, "lots": ["1"], "lot_rule": "SHARE", "lot_amounts": []},
            # A quote not on its page: no per-lot amounts from it.
            {"kind": "GUARANTEE", "requirement": "Εγγύηση", "threshold": None, "source": 2,
             "quote": "εγγύηση 2% ανά τμήμα", "company_status": "UNKNOWN", "company_reason": "-",
             "reserved_to": None, "lots": [], "lot_rule": "PER_LOT", "lot_amounts": [{"lot": "1", "amount": 60000}]},
        ],
    }


async def test_lots_keep_only_the_values_a_read_page_prints(monkeypatch) -> None:
    result = await _read(monkeypatch, _lot_answer([
        {"id": "1", "title": "Λογισμικό", "value_net": 30000, "value_gross": 37200, "source": 1},
        {"id": "2", "title": "Υποστήριξη", "value_net": 10000, "value_gross": None, "source": 1},
    ]), LOTS_PAGE, LOT_TERMS_PAGE)

    first, second = result.lot_list
    # 37.200 is not printed on page 1: only the value without VAT stays.
    assert (first["id"], first["value_net"], first["value_gross"], first["page_number"]) == ("1", 30000, None, 1)
    assert (second["value_net"], second["value_gross"]) == (10000, None)
    assert result.max_lots == 2
    turnover, experience, guarantee = result.requirements
    assert (turnover.lot_rule, turnover.lot_amounts) == ("PER_LOT", [{"lot": "1", "amount": 60000}])
    assert (experience.lot_rule, experience.lots) == ("NONE", ["1"])
    assert (guarantee.quote_found, guarantee.lot_rule, guarantee.lot_amounts) == ("MISSING", "PER_LOT", [])
    # The checklist carries them to the facts check.
    items = requirement_reader.checklist_items(result.as_dict())
    assert (items[0]["lot_rule"], items[0]["lot_amounts"]) == ("PER_LOT", [{"lot": "1", "amount": 60000}])


async def test_one_lot_is_no_choice_of_lots(monkeypatch) -> None:
    result = await _read(monkeypatch, _lot_answer([
        {"id": "1", "title": "Όλο το έργο", "value_net": 30000, "value_gross": None, "source": 1},
    ]), LOTS_PAGE, LOT_TERMS_PAGE)

    assert result.lot_list == [] and result.max_lots is None
    assert [item.lot_rule for item in result.requirements] == ["NONE", "NONE", "NONE"]
    assert all(item.lots == [] for item in result.requirements)


# How readings from before the reader listed lots describe them (live wordings, 30 Dec 2026).
SEVERAL_LOTS = [
    "2 τμήματα: Τμήμα 1 και Τμήμα 2", "2 τμήματα: Τμήμα Α και Τμήμα Β.",
    "3 τμήματα· επιτρέπεται προσφορά σε 1 μόνο τμήμα", "9 ομάδες/παρτίδες",
    "4 τμήματα: 1) Τεχνική Υπηρεσία, 2) Τμήμα Αποχέτευσης, 3) Τμήμα Ηλεκτρομηχανολογικού",
    "Μέγιστος αριθµός παρτίδων για τις οποίες ένας προσφέρων µπορεί να υποβάλει προσφορές: 3",
    "Ναι, 3 τμήματα: ΤΜΗΜΑ 1, ΤΜΗΜΑ 2, ΤΜΗΜΑ 3.", "ΤΜΗΜΑ 1 (Δράσεις 4, 5, 9) και ΤΜΗΜΑ 2 (Δράσεις 15, 16)",
]
ONE_OR_NO_LOT = [
    "1 τμήμα", "1 τμήμα (LOT-0001).", "1 τμήμα: LOT-0001 (Δ8503).", "LOT-0001", "LOT-0001 / ΤΜΗΜΑ 1", "ΟΧΙ",
    "Ένα τμήμα / LOT-0001: Παροχή Υπηρεσιών", "Δεν υποδιαιρείται σε τμήματα.",
    "Η σύμβαση δεν υποδιαιρείται σε τμήματα και θα πραγματοποιηθεί ενιαία και όχι κατά τμήματα.",
    "Τμήμα Α: «Υπολογιστικός και Δικτυακός Εξοπλισμός»",
]


def test_a_tender_in_lots_read_before_lots_were_listed_is_read_once_more() -> None:
    from services.intelligence.requirement_jobs import read_before_lots

    assert all(read_before_lots({"status": "READ", "result": {"lots": text}}) for text in SEVERAL_LOTS)
    assert not any(read_before_lots({"status": "READ", "result": {"lots": text}}) for text in ONE_OR_NO_LOT)
    # Read with lots listed (even none), or not read: nothing to do.
    assert not read_before_lots({"status": "READ", "result": {"lots": "2 τμήματα", "lot_list": []}})
    assert not read_before_lots({"status": "FAILED", "result": {"lots": "2 τμήματα"}})
    assert not read_before_lots({"status": "READ", "result": None})



def test_a_lot_value_printed_on_another_read_page_counts() -> None:
    read = pages("Τμήμα 1: Λογισμικό. Τμήμα 2: Υποστήριξη.", "Όροι συμμετοχής.",
                 "Προϋπολογισμός: Τμήμα 1 30.000,00 €, Τμήμα 2 10.000,00 €.")
    lots = requirement_reader._checked_lots([
        {"id": "1", "title": "Λογισμικό", "value_net": 30000, "value_gross": None, "source": 1},
        {"id": "2", "title": "Υποστήριξη", "value_net": 10000, "value_gross": 12345, "source": 1},
    ], read)
    assert [(lot["value_net"], lot["value_gross"], lot["page_number"]) for lot in lots] == [
        (30000, None, 3), (10000, None, 3)]  # 12.345 is printed nowhere
