"""The measured figures: which period each measurement looks at, when it is
due, when a new one is refused, how odds entries are merged, what the help
page says, and that every answering module reads the shared store."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from services.analytics import calibrations, coming_up, direct_award, figures, odds, payment_record, repeat_purchase
from services.analytics.backtests.odds import merge_entries
from services.analytics.recalibrate import (
    EVERY_DAYS,
    Loaded,
    Period,
    is_due,
    next_due,
    periods,
    sample_size,
    too_small,
)

LOADED = Loaded(last_award=date(2026, 12, 15), history_from=date(2025, 7, 1))


@pytest.fixture(autouse=True)
def _clean_store():
    calibrations.forget()
    yield
    calibrations.forget()


def test_periods_move_with_the_data() -> None:
    found = periods(LOADED, date(2026, 12, 20))
    assert found["payment_record"] == Period(date(2025, 7, 1), date(2026, 12, 20), date(2025, 7, 1))
    # 120 days to follow each request; 90 days of requests.
    assert found["direct_award"] == Period(date(2026, 5, 19), date(2026, 8, 17), date(2025, 7, 1))
    # A yearly renewal must find last year's contract: from July 2026 on.
    assert found["repeat_purchase"] == Period(date(2026, 7, 3), date(2026, 8, 17), date(2025, 7, 1))
    # The anniversary window closes 395 days after signing.
    assert found["coming_up"] == Period(date(2025, 7, 1), date(2025, 11, 15), date(2025, 7, 1))
    # A year of history before every award in the sample.
    assert found["odds"] == Period(date(2026, 7, 1), date(2026, 12, 15), date(2025, 7, 1))

    later = periods(Loaded(last_award=date(2027, 6, 30), history_from=date(2025, 7, 1)), date(2027, 7, 1))
    assert later["odds"].since == date(2026, 12, 29)          # the last six months
    assert later["coming_up"].until == date(2026, 5, 31)
    assert later["direct_award"].until == date(2027, 3, 2)


def test_too_little_history_skips_with_the_reason() -> None:
    found = periods(Loaded(last_award=date(2026, 3, 31), history_from=date(2025, 7, 1)), date(2026, 4, 1))
    assert isinstance(found["payment_record"], Period)
    for name in ("repeat_purchase", "coming_up", "odds"):
        assert isinstance(found[name], str) and found[name].startswith("not enough history"), name


def test_a_measurement_is_due_on_the_calendar_day_its_interval_ends() -> None:
    night = datetime(2026, 12, 27, 0, 30, tzinfo=timezone.utc)          # 02:30 in Athens
    evening = datetime(2026, 12, 20, 20, 1, tzinfo=timezone.utc)        # 22:01 in Athens, a run by hand
    assert is_due("coming_up", None, night)
    assert next_due("coming_up", evening) == date(2026, 12, 27)
    assert is_due("coming_up", evening, night)                          # not a day late
    assert not is_due("coming_up", evening, night - timedelta(days=1))
    late = datetime(2026, 12, 20, 22, 30, tzinfo=timezone.utc)          # already the 21st in Athens
    assert next_due("coming_up", late) == date(2026, 12, 28)
    assert not is_due("odds", night - timedelta(days=7), night)
    assert is_due("odds", night - timedelta(days=28), night)
    assert next_due("odds", None) is None


def test_a_much_smaller_sample_is_refused() -> None:
    assert too_small(400, 1000)
    assert not too_small(500, 1000)
    assert not too_small(10, 0)  # nothing to compare with


def test_sample_sizes_read_each_shape() -> None:
    assert sample_size("payment_record", {"record": {"contracts": 12}}) == 12
    assert sample_size("coming_up", {"kinds": {"A": {"contracts": 3}, "B": {"contracts": 4}}}) == 7
    assert sample_size("direct_award", {"bands": {"x": {"requests": 5}, "y": {"requests": 6}}}) == 11
    assert sample_size("repeat_purchase", {"overall": {"direct_awards": 9}}) == 9
    entries = [
        {"procedures": "COMPETITIVE", "min_history_months": 3, "bands": [{"tenders": 50, "check_tenders": 50}]},
        {"procedures": "COMPETITIVE", "min_history_months": 12, "tenders": 80, "bands": []},
    ]
    assert sample_size("odds", {"entries": entries}) == 80  # the full-history entries when there are any
    assert sample_size("odds", None) == 0


def _entry(procedures: str, low: int, high: int, tenders: int = 100) -> dict:
    return {"procedures": procedures, "min_history_months": low, "max_history_months": high, "tenders": tenders,
            "bands": [{"below": 101.0, "tenders": tenders // 2, "newcomer_pct": 20.0}]}


def test_a_new_full_history_entry_replaces_the_old_one_of_its_procedures_only() -> None:
    entries = [_entry("COMPETITIVE", 3, 4), _entry("COMPETITIVE", 12, 17), _entry("DIRECT", 12, 17)]
    merged = merge_entries(entries, _entry("COMPETITIVE", 13, 18, tenders=2000))
    assert [(e["procedures"], e["min_history_months"], e["tenders"]) for e in merged] == [
        ("COMPETITIVE", 3, 100), ("COMPETITIVE", 12, 2000), ("DIRECT", 12, 100),
    ]
    renewed = next(e for e in merged if e["tenders"] == 2000)
    assert renewed["sampled_history_months"] == [13, 18]
    # Still found for the depth the app looks at.
    assert odds.find_entry(tuple(merged), procedures="COMPETITIVE", history_months=18)["tenders"] == 2000
    assert odds.find_entry(tuple(merged), procedures="COMPETITIVE", history_months=12)["tenders"] == 2000

    shallow = merge_entries(entries, _entry("COMPETITIVE", 3, 4, tenders=7))
    assert [e["tenders"] for e in shallow if e["procedures"] == "COMPETITIVE"] == [7, 100]


def test_every_answering_module_reads_the_shared_store(monkeypatch) -> None:
    files = {name: calibrations._file(name) for name in calibrations.NAMES}
    assert all(files.values()), "each module ships the figures it starts with"
    assert odds.load_calibration() == tuple(files["odds"]["entries"])
    assert coming_up.load_calibration() == files["coming_up"]
    assert direct_award.load_calibration() == files["direct_award"]
    assert repeat_purchase.load_calibration() == files["repeat_purchase"]
    assert payment_record.load_calibration() == files["payment_record"]

    stored = {
        "odds": {"entries": [_entry("COMPETITIVE", 12, 17)]},
        "coming_up": {"kinds": {}},
        "direct_award": {"bands": {}},
        "repeat_purchase": {"overall": {}},
        "payment_record": {"record": None},
    }
    monkeypatch.setattr(calibrations, "_loaded", {
        name: calibrations.Calibration(name=name, data=data, source=calibrations.DATABASE)
        for name, data in stored.items()
    })
    assert odds.load_calibration() == tuple(stored["odds"]["entries"])
    assert coming_up.load_calibration() == stored["coming_up"]
    assert direct_award.load_calibration() == stored["direct_award"]
    assert repeat_purchase.load_calibration() == stored["repeat_purchase"]
    assert payment_record.load_calibration() == stored["payment_record"]
    assert calibrations.in_use("odds").source == calibrations.DATABASE

    calibrations.forget()
    assert calibrations.in_use("odds").source == calibrations.FILE


def test_the_help_page_lists_every_measured_set_in_plain_words() -> None:
    items = {item["name"]: item for item in figures.listing()}
    assert set(items) == set(calibrations.NAMES)
    for item in items.values():
        assert item["source"] == calibrations.FILE
        assert item["measured_on"] and item["period_from"] and item["period_to"]
        assert item["sample"] > 0 and item["lines"], item["name"]
        assert item["every_days"] == EVERY_DAYS[item["name"]]
        assert item["next_measurement"] is None   # the next nightly run, until the first measurement
    assert "επέτειο" in items["coming_up"]["lines"][0]
    assert any("απευθείας ανάθεση" in line for line in items["direct_award"]["lines"])
    assert "των συμβάσεων" in items["payment_record"]["lines"][0]
    assert not any("του " in line.split(":")[0] for line in items["payment_record"]["lines"])  # the country, not a buyer


def test_the_verdicts_track_record_is_shown_with_the_odds() -> None:
    entry = {**_entry("COMPETITIVE", 12, 17),
             "verdicts": {"GO": {"tenders": 942, "newcomer_won_pct": 34.6},
                          "SKIP": {"tenders": 934, "newcomer_won_pct": 4.2}},
             "rules": {"SAME_WINNER": {"tenders": 300, "incumbent_known": 280, "incumbent_kept_pct": 76.0}}}
    shown = figures.lines("odds", {"entries": [entry]})
    assert shown[1] == ("Έλεγχος στο ίδιο δείγμα, πόσο συχνά κέρδισε εταιρεία νέα για τον φορέα όπου η απάντηση "
                        "ήταν: «Ναι» 35% από 942, «Όχι» 4% από 934.")
    assert shown[2].endswith("εκείνη κέρδισε ξανά το 76% από 280.")


def test_first_purchases_are_calibrated_apart_when_there_are_enough() -> None:
    import uuid as _uuid

    from services.analytics.backtests.odds import Outcome, Sample, calibration_entry

    def outcomes(first: int) -> list[Outcome]:
        made = []
        for i in range(2400):
            is_first = i < first
            made.append(Outcome(
                process_id=_uuid.UUID(int=i), procedures="COMPETITIVE", history_months=14, winnability="OPEN",
                verdict="GO", rule="GOOD_ODDS", score=float(i % 100),
                newcomer_won=(i % 2 == 0) if is_first else (i % 10 == 0),
                incumbent_known=not is_first, incumbent_kept=False, first_purchase=is_first,
            ))
        return made

    sample = Sample(since=date(2026, 7, 1), until=date(2026, 12, 15))
    split = calibration_entry(outcomes(400), sample)
    assert split["tenders"] == 2400
    first = split["first_purchase_bands"]
    fitted = sum(band["tenders"] for band in first)
    assert 150 < fitted < 250 and fitted + sum(band["check_tenders"] for band in first) == 400
    assert all(40 <= band["newcomer_pct"] <= 60 for band in first)
    assert all(band["newcomer_pct"] <= 20 for band in split["bought_before_bands"])
    # `bands` still covers every tender, for code that does not know the split.
    assert sum(band["tenders"] + band["check_tenders"] for band in split["bands"]) == 2400
    # Too few first purchases to set bands on: one set for all, as before.
    few = calibration_entry(outcomes(40), sample)
    assert "first_purchase_bands" not in few and "bought_before_bands" not in few


def test_the_help_page_says_how_first_purchases_did() -> None:
    entry = {**_entry("COMPETITIVE", 12, 17),
             "first_purchase_bands": [{"below": 40.0, "tenders": 80, "check_tenders": 75, "newcomer_pct": 41.0},
                                      {"below": 101.0, "tenders": 70, "check_tenders": 72, "newcomer_pct": 63.0}]}
    shown = figures.lines("odds", {"entries": [entry]})
    assert shown[1] == ("Από αυτές, όπου ο φορέας ανέθετε τέτοιο αντικείμενο πρώτη φορά (297 περιπτώσεις), "
                        "εταιρεία νέα για τον φορέα κέρδισε από 41% έως 63%· αυτές μετρήθηκαν χωριστά.")
