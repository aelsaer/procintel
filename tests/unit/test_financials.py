"""Reading turnover and profit from a filed income statement."""

from __future__ import annotations

from decimal import Decimal

from services.web_intel.financials import amount, parse_statement

# Rows as rebuilt from a statement filed in ΓΕΜΗ (Ν. 4308/2014 layout, by function).
STATEMENT = """
13η ΧΡΗΣΗ - ΙΣΟΛΟΓΙΣΜΟΣ ΤΗΣ 31ης ΔΕΚΕΜΒΡΙΟΥ 2025 (01 ΙΑΝΟΥΑΡΙΟΥ-31 ΔΕΚΕΜΒΡΙΟΥ)
Κατάσταση αποτελεσμάτων κατά λειτουργία
Ατομικές χρηματοοικονομικές καταστάσεις
(Αρ.ΓΕΜΗ:000000000000)
2025 2024
Κύκλος εργασιών (καθαρός) 1.536.123,69 1.176.916,36
Κόστος πωλήσεων -559.025,20 -497.309,96
Μικτό αποτέλεσμα 977.098,49 679.606,40
Λοιπά έσοδα 1.551.602,73 1.432.699,16
Σύνολο 2.528.701,22 2.112.305,56
Έξοδα διοίκησης -1.780.040,81 -1.584.055,29
Λοιπά έσοδα και κέρδη 578,51 13,23
Αποτελέσματα προ τόκων και φόρων 561.988,37 356.691,51
Αποτελέσματα προ φόρων 559.879,90 354.097,33
Φόρος εισοδήματος -130.716,29 -94.200,40
Αποτελέσματα μετά από φόρους 429.163,61 259.896,93
""".strip().splitlines()


def test_amounts_in_greek_notation() -> None:
    assert amount("1.536.123,69") == Decimal("1536123.69")
    assert amount("-559.025,20") == Decimal("-559025.20")
    assert amount("(2.165,67)") == Decimal("-2165.67")
    assert amount("940") == Decimal("940")


def test_both_years_are_read_and_other_gains_are_not_other_income() -> None:
    current, previous = parse_statement(STATEMENT)
    assert (current.fiscal_year, previous.fiscal_year) == (2025, 2024)
    assert current.turnover == Decimal("1536123.69")
    assert current.other_income == Decimal("1551602.73")  # not "Λοιπά έσοδα και κέρδη"
    assert current.profit_before_tax == Decimal("559879.90")
    assert previous.profit_after_tax == Decimal("259896.93")


def test_a_header_with_words_and_a_note_column_are_understood() -> None:
    lines = ["Ποσά σε ευρώ", "Σημ. Χρήση 2023 Χρήση 2022",
             "Κύκλος εργασιών (καθαρός) 4 200.000,00 150.000,00",
             "Κόστος πωλήσεων (120.000,00) (100.000,00)",
             "Μικτό αποτέλεσμα 80.000,00 50.000,00",
             "Κέρδη (ζημίες) προ φόρων 12.000,00 (3.000,00)"]
    current, previous = parse_statement(lines)
    assert (current.fiscal_year, current.turnover, current.profit_before_tax) == (
        2023, Decimal("200000.00"), Decimal("12000.00"))
    assert previous.profit_before_tax == Decimal("-3000.00")


def test_columns_that_do_not_add_up_are_not_kept() -> None:
    broken = [line.replace("977.098,49", "977.000,00") for line in STATEMENT]
    assert parse_statement(broken) == []


def test_nothing_is_guessed_without_the_statement() -> None:
    assert parse_statement([]) == []
    assert parse_statement(["Κύκλος εργασιών.", "Η Εταιρεία σημείωσε τζίρο 1.536.123,69 ευρώ"]) == []
    no_years = [line for line in STATEMENT if line != "2025 2024"]
    assert parse_statement(no_years) == []


def test_the_reader_is_told_the_turnover_and_the_three_year_average() -> None:
    from services.intelligence.requirement_reader import turnover_lines

    years = [{"fiscal_year": 2023, "turnover": 600000}, {"fiscal_year": 2025, "turnover": 1500000},
             {"fiscal_year": 2024, "turnover": 1200000}]
    assert turnover_lines(years) == [
        "Κύκλος εργασιών από τους ισολογισμούς στο ΓΕΜΗ: 2025: 1.500.000 €, 2024: 1.200.000 €, 2023: 600.000 €."
        " Μέσος όρος 2023–2025: 1.100.000 €."
    ]
    # A missing year: no average, the years are listed as they are.
    gap = turnover_lines([{"fiscal_year": 2025, "turnover": 10}, {"fiscal_year": 2023, "turnover": 20},
                          {"fiscal_year": 2022, "turnover": 30}])
    assert "Μέσος όρος" not in gap[0]
    assert turnover_lines([]) == []
