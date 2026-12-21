"""Figures from financial statements filed in ΓΕΜΗ.

Greek companies file their statements as PDFs in the layout of the Greek
accounting standards (Ν. 4308/2014): the income statement lists turnover,
cost of sales, gross profit, other income and profit before and after tax,
each for the year and the year before. The PDF's text stream lists the labels
and the amounts in separate blocks, so the rows are rebuilt from where each
piece of text sits on the page.

Only statements with a text layer can be read; a scanned statement gives no
figures, and nothing is guessed. A statement is kept only when its gross
profit equals turnover less cost of sales, as a check that the columns were
read right.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Iterable

import pypdfium2 as pdfium

# The first line that starts with one of these, per figure. "Λοιπά έσοδα"
# must not match "Λοιπά έσοδα και κέρδη", the gains further down.
_LABELS: dict[str, tuple[str, ...]] = {
    "turnover": ("Κύκλος εργασιών (καθαρός)", "Κύκλος εργασιών"),
    "cost_of_sales": ("Κόστος πωλήσεων",),
    "gross_profit": ("Μικτό αποτέλεσμα", "Μικτά αποτελέσματα", "Μικτό κέρδος"),
    "other_income": ("Λοιπά συνήθη έσοδα", "Λοιπά έσοδα"),
    "profit_before_tax": ("Αποτελέσματα προ φόρων", "Κέρδη (ζημίες) προ φόρων", "Κέρδη προ φόρων"),
    "profit_after_tax": (
        "Αποτελέσματα μετά από φόρους", "Αποτελέσματα μετά φόρων", "Καθαρά αποτελέσματα μετά από φόρους",
        "Κέρδη (ζημίες) μετά από φόρους",
    ),
}
_NOT_THESE = ("Λοιπά έσοδα και κέρδη",)
_AMOUNT = re.compile(r"(?<![\d.,])(\(?-?\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?\)?)(?![\d.,])")
_YEARS = re.compile(r"\b(20[0-4]\d)\b")
# The column header holds the years and at most these words.
_HEADER_WORDS = re.compile(r"(?i)χρήσης?|χρήση|σημ(?:είωση|\.)?|ποσά|σε|ευρώ|€|1/1|31/12|31\.12")
_WORD = re.compile(r"[^\W\d_]{3,}")
# Lines read below the turnover line before giving up on the statement.
_STATEMENT_LINES = 60


@dataclass(frozen=True)
class YearFigures:
    fiscal_year: int
    turnover: Decimal | None = None
    cost_of_sales: Decimal | None = None
    gross_profit: Decimal | None = None
    other_income: Decimal | None = None
    profit_before_tax: Decimal | None = None
    profit_after_tax: Decimal | None = None


def amount(text: str) -> Decimal | None:
    """A Greek amount: 1.536.123,69, -559.025,20 or (559.025,20)."""
    text = text.strip()
    negative = text.startswith("(") and text.endswith(")") or text.startswith("-")
    digits = text.strip("()-").replace(".", "").replace(",", ".")
    try:
        value = Decimal(digits)
    except InvalidOperation:
        return None
    return -value if negative else value


def page_lines(page: pdfium.PdfPage) -> list[str]:
    """The page's text as lines, left to right, rebuilt from text positions."""
    text_page = page.get_textpage()
    runs = []
    for index in range(text_page.count_rects()):
        left, bottom, right, top = text_page.get_rect(index)
        text = text_page.get_text_bounded(left, bottom, right, top).strip()
        if text:
            runs.append(((bottom + top) / 2, top - bottom, left, text))
    runs.sort(key=lambda run: (-run[0], run[2]))
    lines: list[str] = []
    current: list[tuple[float, str]] = []
    line_middle = None
    for middle, height, left, text in runs:
        if line_middle is not None and abs(middle - line_middle) > max(height, 4.0) * 0.5:
            lines.append(" ".join(piece for _, piece in sorted(current)))
            current = []
        if not current:
            line_middle = middle
        current.append((left, text))
    if current:
        lines.append(" ".join(piece for _, piece in sorted(current)))
    return lines


def _figure_of(line: str) -> tuple[str, str] | None:
    text = " ".join(line.split())
    if any(text.startswith(label) for label in _NOT_THESE):
        return None
    for figure, labels in _LABELS.items():
        for label in labels:
            if text.startswith(label):
                return figure, text[len(label):]
    return None


def parse_statement(lines: Iterable[str]) -> list[YearFigures]:
    """The income statement's figures per year, or nothing when it is not
    found or does not add up."""
    lines = list(lines)
    start = next((index for index, line in enumerate(lines) if _figure_of(line) and _figure_of(line)[0] == "turnover"
                  and _AMOUNT.search(_figure_of(line)[1])), None)
    if start is None:
        return []
    years: list[int] = []
    for line in reversed(lines[max(0, start - 12):start]):
        found = [int(year) for year in _YEARS.findall(line)]
        if 1 <= len(found) <= 2 and not _WORD.search(_HEADER_WORDS.sub("", line)):
            years = found
            break
    if not years or (len(years) == 2 and abs(years[0] - years[1]) != 1):
        return []
    values: dict[str, list[Decimal | None]] = {}
    for line in lines[start:start + _STATEMENT_LINES]:
        found = _figure_of(line)
        if found is None or found[0] in values:
            continue
        figure, rest = found
        amounts = [amount(token) for token in _AMOUNT.findall(rest)]
        if len(amounts) == len(years):
            values[figure] = amounts
        elif len(amounts) > len(years):  # a note number before the amounts
            values[figure] = amounts[-len(years):]
    if "turnover" not in values or "profit_before_tax" not in values:
        return []
    figures = [
        YearFigures(fiscal_year=year, **{figure: column[index] for figure, column in values.items()})
        for index, year in enumerate(years)
    ]
    for year in figures:
        if None not in (year.turnover, year.cost_of_sales, year.gross_profit):
            cost = year.cost_of_sales if year.cost_of_sales <= 0 else -year.cost_of_sales
            if abs(year.turnover + cost - year.gross_profit) > 1:
                return []
    return figures


def read_statement(payload: bytes, *, max_pages: int = 80) -> list[YearFigures]:
    document = pdfium.PdfDocument(payload)
    try:
        for index in range(min(len(document), max_pages)):
            figures = parse_statement(page_lines(document[index]))
            if figures:
                return figures
    finally:
        document.close()
    return []
