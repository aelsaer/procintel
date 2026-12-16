"""ΓΕΜΗ filings: kind from the subject, fiscal year from the decision date.

The summaries below are ΓΕΜΗ application-type names as stored in December
2026; their years are the first year the type applies to."""

from __future__ import annotations

from datetime import date

import pytest

from services.web_intel.filings import (
    BOARD,
    CAPITAL,
    FINANCIAL_STATEMENTS,
    OTHER,
    STATUTES,
    classify,
    fiscal_year,
    parse_filings,
)

AUTOMATED_2019 = "AE - (Αυτοματοποιημένη Καταχώριση) Ισολογισμός Χρήσης 2019 και μετά Με εκλογή ελεγκτών"
APPLIES_FROM_2016 = (
    "(AE) Αίτηση καταχώρησης απόφασης ΓΣ για την «Έγκριση οικονομικών καταστάσεων» ME εκλογή ελεγκτών και "
    "Καταχώρισης Ισολογισμού κατά Ε.Λ.Π -Ελληνικά Λογιστικά Πρότυπα ή Δ.Λ.Π. (Αφορά Χρήσεις που λήγουν "
    "07/07/2016 και META)"
)
APPROVAL = (
    "Καταχώρηση απόφασης του αρμόδιου οργάνου (Γενική Συνέλευση / Συνέλευση Εταίρων) για την έγκριση "
    "οικονομικών καταστάσεων με εκλογή ελεγκτών"
)


@pytest.mark.parametrize(("subject", "summary", "kind"), [
    (APPROVAL, AUTOMATED_2019, FINANCIAL_STATEMENTS),
    ("Ανακοίνωση εκλογής ελεγκτών", AUTOMATED_2019, OTHER),           # filed with the statements, not them
    ("Ανακοίνωση έγκρισης οικονομικών καταστάσεων & εκλογής ελεγκτών", None, FINANCIAL_STATEMENTS),
    ("Ανακοίνωση δημοσίευσης ισολογισμού (με επισυναπτόμενο ισολογισμό)", None, FINANCIAL_STATEMENTS),
    ("Εκλογή ΔΣ και συγκρότηση αυτού σε σώμα", None, BOARD),
    ("Ανακοίνωση τροποποίησης καταστατικού ", "ΠΡΑΚΤΙΚΟ ΔΣ - ΔΗΜΟΣΙΕΥΣΗ ΟΙΚΟΝΟΜΙΚΩΝ ΚΑΤΑΣΤΑΣΕΩΝ", STATUTES),
    ("Λοιπές ανακοινώσεις", "1) ΕΓΚΡΙΣΗ ΕΤΗΣΙΩΝ ΟΙΚΟΝΟΜΙΚΩΝ ΚΑΤΑΣΤΑΣΕΩΝ ΧΡΗΣΗΣ 2014", FINANCIAL_STATEMENTS),
    ("Λοιπές ανακοινώσεις", None, OTHER),
    ("Ανακοίνωση τροποποίησης καταστατικού ", "ΤΡΟΠΟΠΟΙΗΣΗ ΑΡΘΡΟΥ 5- ΜΕΙΩΣΗ ΜΕΤΟΧΙΚΟΥ ΚΕΦΑΛΑΙΟΥ", CAPITAL),
    ("Ανακοίνωση τροποποίησης καταστατικού ",
     "Αίτηση καταχώρησης απόφασης ΓΣ για την Tροποποίηση καταστατικού (Με κεφάλαιο ΑΝΩ των 3 εκατ.)", STATUTES),
])
def test_the_subject_decides_the_kind(subject, summary, kind):
    assert classify(subject, summary) == kind


@pytest.mark.parametrize(("summary", "decided", "registered", "year"), [
    (AUTOMATED_2019, date(2026, 6, 27), date(2026, 7, 16), 2025),   # not 2019
    (AUTOMATED_2019, date(2020, 7, 30), None, 2019),
    (APPLIES_FROM_2016, date(2018, 9, 1), None, 2017),              # not 2016
    ("AE - Οικονομικές Καταστάσεις με XBRL", date(2024, 6, 30), None, 2023),
    ("1) ΕΓΚΡΙΣΗ ΕΤΗΣΙΩΝ ΟΙΚΟΝΟΜΙΚΩΝ ΚΑΤΑΣΤΑΣΕΩΝ ΧΡΗΣΗΣ 2014 ΚΑΙ ΕΚΛΟΓΗ ΕΛΕΓΚΤΩΝ", date(2015, 6, 30), None, 2014),
    ("Έγκριση ισολογισμού χρήσης 2009", date(2026, 6, 30), None, 2025),  # implausible for a 2026 decision
    ("Έγκριση ισολογισμού", None, date(2025, 8, 1), 2024),          # no decision date: registration date
    (None, None, None, None),
])
def test_fiscal_year_comes_from_the_decision_unless_free_text_names_it(summary, decided, registered, year):
    assert fiscal_year(summary, decided, registered) == year


def test_parse_filings_keeps_summaries_only_for_kinds_that_need_them():
    body = {"decision": [
        {"kak": "1", "decisionSubject": APPROVAL, "summary": AUTOMATED_2019,
         "dateAssemblyDecided": "2026-06-27", "dateRegistrated": "2026-07-16T00:00:00Z",
         "assemblyDecisionUrl": "https://example.test/1.pdf"},
        {"kak": "2", "decisionSubject": "Ανακοίνωση εκλογής ελεγκτών", "summary": AUTOMATED_2019,
         "dateAssemblyDecided": "2026-06-27", "dateRegistrated": "2026-07-16",
         "assemblyDecisionUrl": "http://example.test/2.pdf"},
        {"kak": "3", "decisionSubject": "Εκλογή ΔΣ και συγκρότηση αυτού σε σώμα",
         "summary": "Πρόεδρος ο Ιωάννης Παπαδόπουλος", "dateRegistrated": "2023-06-29"},
    ]}
    filings = {filing.reference: filing for filing in parse_filings(body)}
    statements, auditors, board = filings["1"], filings["2"], filings["3"]
    assert (statements.kind, statements.fiscal_year, statements.summary) == (FINANCIAL_STATEMENTS, 2025, AUTOMATED_2019)
    assert statements.document_url == "https://example.test/1.pdf"
    assert (auditors.kind, auditors.fiscal_year, auditors.summary) == (OTHER, None, None)
    assert auditors.document_url is None  # only https links are kept
    assert (board.kind, board.summary) == (BOARD, None)  # names people: subject only
