from __future__ import annotations

import re
from decimal import Decimal

from services.analytics import top_suppliers as ts
from services.search_index.lexical import normalize_lexical_text


def _matches(pattern: str, text: str) -> bool:
    return re.search(pattern, normalize_lexical_text(text)) is not None


def test_phrase_pattern_wants_the_words_in_order_and_close():
    pattern = ts.phrase_pattern("υποστήριξη λογισμικού")
    assert _matches(pattern, "Υπηρεσίες υποστήριξης λογισμικού")
    assert _matches(pattern, "Υπηρεσίες υποστήριξης του λογισμικού")
    # 72000000: both words, far apart and in the other order.
    assert not _matches(
        pattern,
        "Υπηρεσίες τεχνολογίας των πληροφοριών: παροχή συμβουλών, ανάπτυξη λογισμικού, Διαδίκτυο και υποστήριξη",
    )
    assert not _matches(pattern, "Πακέτα λογισμικού για υποστήριξη εδάφους αεροπλοΐας")
    assert ts.phrase_pattern("και για") is None


def test_public_row_hides_sole_traders_only():
    company = ts.public_row({"entity_id": "e1", "canonical_name": "ΑΛΦΑ ΑΕ", "afm": "094000000",
                             "contracts": 3, "recorded_value": Decimal("10"), "legal_form": None})
    assert (company["canonical_name"], company["afm"], company["sole_trader"]) == ("ΑΛΦΑ ΑΕ", "094000000", False)
    by_registry = ts.public_row({"entity_id": "e2", "canonical_name": "Beta Solutions", "afm": "1",
                                 "contracts": 1, "recorded_value": None, "legal_form": "ΑΝΩΝΥΜΗ ΕΤΑΙΡΕΙΑ"})
    assert by_registry["canonical_name"] == "Beta Solutions"
    person = ts.public_row({"entity_id": "e3", "canonical_name": "ΓΕΩΡΓΙΟΣ ΠΑΠΑΔΟΠΟΥΛΟΣ", "afm": "012345678",
                            "contracts": 2, "recorded_value": Decimal("5"), "legal_form": None})
    assert (person["canonical_name"], person["afm"], person["entity_id"]) == (ts.SOLE_TRADER, None, None)
    assert person["contracts"] == 2
    registered_sole = ts.public_row({"entity_id": "e4", "canonical_name": "ΔΕΛΤΑ ΑΕ", "afm": "1",
                                     "contracts": 1, "recorded_value": None, "legal_form": "Ατομική Επιχείρηση"})
    assert registered_sole["sole_trader"] is True


def test_cpv_prefix_keeps_the_division():
    assert ts.cpv_prefix("72261000") == "72261"
    assert ts.cpv_prefix("90000000") == "90"  # not "9", which is every division from 90 to 99
    assert ts.cpv_prefix("30000000") == "30" and ts.cpv_prefix("90919300") == "909193"


def test_cpv_patterns_count_broad_codes_alone_and_compress_whole_branches():
    catalogue = ["90000000", "90100000", "90900000", "90910000", "90911000", "90911100", "90911200", "90919000",
                 "48000000", "48100000", "48110000", "48120000"]
    # 90000000 also holds sewage, so it counts only as itself; 90911200 counts with its sub-codes.
    assert ts.cpv_patterns(["90000000", "90910000", "90911000", "90911200"], catalogue) == [
        "90000000%", "90910000%", "90911000%", "909112%"]
    # Every code of division 48 is in scope: one pattern.
    assert ts.cpv_patterns(["48000000"], catalogue) == ["48%"]
    assert ts.cpv_patterns(["48100000", "48110000"], catalogue) == ["48100000%", "4811%"]
    assert ts.cpv_patterns([], catalogue) == []
