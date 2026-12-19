"""Telling a repeat purchase and a framework call-off from the title."""

from __future__ import annotations

from datetime import date

import pytest

from services.analytics.repeat_purchase import (
    MIN_CASES,
    EarlierContract,
    find_repeat,
    is_framework_call_off,
    repeat_odds,
    title_similarity,
    title_words,
)


def contract(title: str, signed_on: date, *suppliers: str, process_id: str = "earlier") -> EarlierContract:
    return EarlierContract(
        process_id=process_id, signed_on=signed_on, title=title, words=title_words(title),
        supplier_ids=frozenset(suppliers), supplier_names=tuple(s.upper() for s in suppliers),
    )


def test_titles_compare_without_accents_endings_or_procurement_words() -> None:
    first = title_words("Πρωτογενές αίτημα: Συντήρηση και υποστήριξη λογισμικού ACE ERP για το έτος 2027")
    second = title_words("ΣΥΝΤΗΡΗΣΗΣ - ΥΠΟΣΤΗΡΙΞΗΣ ΛΟΓΙΣΜΙΚΟΥ ACE ERP")
    assert first == second == frozenset({"ΣΥΝΤΗΡ", "ΥΠΟΣΤΗ", "ΛΟΓΙΣΜ"})  # ACE/ERP are shorter than 4 letters
    assert title_similarity(first, second) == 1.0


def test_generic_titles_never_match() -> None:
    generic = title_words("ΑΙΤΗΜΑ ΕΚΔΟΣΗΣ ΑΠΟΦΑΣΗΣ ΑΝΑΛΗΨΗΣ ΥΠΟΧΡΕΩΣΗΣ")
    assert generic == frozenset()
    assert title_similarity(generic, generic) == 0.0


def test_repeat_is_the_most_similar_earlier_contract_and_the_latest_on_a_tie() -> None:
    earlier = [
        contract("Συντήρηση λογισμικού Docutracks", date(2025, 9, 1), "old"),
        contract("Συντήρηση λογισμικού Docutracks", date(2026, 3, 1), "current"),
        contract("Προμήθεια γραφικής ύλης", date(2026, 5, 1), "stationer"),
    ]
    found = find_repeat("Υπηρεσίες συντήρησης λογισμικού DOCUTRACKS 2027", earlier, before=date(2026, 12, 1))
    assert found is not None
    assert (found.signed_on, found.supplier_ids, found.similarity) == (date(2026, 3, 1), ("current",), 1.0)


def test_repeat_ignores_its_own_process_later_contracts_and_weak_matches() -> None:
    earlier = [
        contract("Συντήρηση λογισμικού Docutracks", date(2026, 3, 1), "same", process_id="this"),
        contract("Συντήρηση λογισμικού Docutracks", date(2026, 12, 5), "later"),
        contract("Συντήρηση κλιματιστικών μονάδων", date(2026, 3, 1), "other"),
    ]
    assert find_repeat("Συντήρηση λογισμικού Docutracks", earlier, before=date(2026, 12, 1), process_id="this") is None


@pytest.mark.parametrize("title", [
    "ΑΙΤΗΜΑ ΠΑΡΟΧΗΣ ΥΠΗΡΕΣΙΩΝ ΣΤΟ ΠΛΑΙΣΙΟ ΤΗΣ ΣΥΜΦΩΝΙΑΣ ΠΛΑΙΣΙΟ 01/26 ΜΕ ΑΔΑΜ 26SYMV018368816",
    "ΝΕΥΡΟΧΕΙΡΟΥΡΓΙΚΆ ΒΑΜΒΆΚΙΑ (PATTIES) (ΣΥΜΦΩΝΙΑ ΠΛΑΙΣΙΟ 41/2023_ΕΚΑΠΥ_1/2022",
    "Ενεργοποίηση 3ης Εκτελεστικής Σύμβασης Προμήθειας \"Ξίφος με Θύσανο Πλήρες\" Σ-Π 4/22",
    "Συντήρηση και επισκευή οχημάτων καθαριότητας, Τμήμα 1 (14η Εκτελεστική)",
    "Υπηρεσίες βάσει συμφωνίας-πλαισίου",
])
def test_call_offs_are_recognised(title: str) -> None:
    assert is_framework_call_off(title)


@pytest.mark.parametrize("title", [
    "Παροχή υπηρεσιών μουσικής συναυλίας στο πλαίσιο των πολιτιστικών εκδηλώσεων",
    "Παροχή υπηρεσιών εναρμόνισης με το Εθνικό Πλαίσιο Απαιτήσεων Κυβερνοασφάλειας",
    "Σύναψη συμφωνίας-πλαισίου για την προμήθεια αναλωσίμων",
    "Πρωτογενές αίτημα διενέργειας διαγωνισμού για συμφωνία πλαίσιο υπηρεσιών καθαρισμού",
    None,
])
def test_other_frameworks_and_contexts_are_not_call_offs(title: str | None) -> None:
    assert not is_framework_call_off(title)


def test_repeat_odds_use_the_division_only_with_enough_cases() -> None:
    calibration = {
        "overall": {"cases": 4585, "new_supplier_pct": 13.1},
        "divisions": {"72": {"cases": 102, "new_supplier_pct": 10.8}, "48": {"cases": MIN_CASES - 1, "new_supplier_pct": 30.0}},
    }
    assert repeat_odds("72", calibration) == {"scope": "72", "cases": 102, "new_supplier_pct": 10.8}
    assert repeat_odds("48", calibration)["scope"] is None
    assert repeat_odds(None, calibration)["new_supplier_pct"] == 13.1
    assert repeat_odds("72", {}) is None
