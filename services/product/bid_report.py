"""Next actions and the portable PDF of the bid report (the verdict is in verdict.py)."""

from __future__ import annotations

import os
import unicodedata
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from .verdict import CONSIDER, GO_WITH_PARTNER, SKIP


def recommended_actions(
    *,
    verdict: str,
    missing_requirements: Iterable[dict[str, Any]],
    missing_certificates: Iterable[dict[str, Any]],
    deadline: datetime | None,
    partner_for: Iterable[str] = (),
) -> list[dict[str, str]]:
    """What to do now. A tender to skip gets no homework."""
    if verdict in ("WATCH", "CHECK_INVITATION"):
        return [{"type": "LEAD", "priority": "NORMAL", "label": (
            "Επιβεβαιώστε την πρόσκληση με τον φορέα." if verdict == "CHECK_INVITATION"
            else "Παρακολουθήστε τη δημοσίευση διακήρυξης."
        )}]
    if verdict == SKIP:
        return [{
            "type": "DECISION", "priority": "NORMAL",
            "label": "Καταγράψτε ότι δεν συμμετέχετε και τον λόγο.",
        }]
    actions: list[dict[str, str]] = []
    if verdict == GO_WITH_PARTNER:
        needs = ", ".join(partner_for)
        actions.append({
            "type": "PARTNER", "priority": "URGENT",
            "label": f"Βρείτε συνεργάτη για: {needs}" if needs else "Βρείτε συνεργάτη",
        })
    for requirement in list(missing_requirements)[:5]:
        actions.append(
            {
                "type": "REQUIREMENT",
                "priority": "URGENT" if requirement.get("mandatory") else "NORMAL",
                "label": f"Κάλυψη απαίτησης: {requirement.get('title', 'χωρίς τίτλο')}",
            }
        )
    for certificate in list(missing_certificates)[:4]:
        actions.append(
            {
                "type": "CERTIFICATE",
                "priority": "HIGH",
                "label": f"Εξασφάλιση πιστοποιητικού: {certificate.get('title', 'χωρίς τίτλο')}",
            }
        )
    if deadline is not None:
        actions.append(
            {
                "type": "DEADLINE",
                "priority": "HIGH",
                "label": f"Υποβολή προσφοράς έως {deadline.astimezone(_ATHENS):%d/%m/%Y %H:%M}",
            }
        )
    actions.append({
        "type": "DECISION",
        "priority": "HIGH" if verdict == CONSIDER else "NORMAL",
        "label": (
            "Διαβάστε τη διακήρυξη και αποφασίστε αν αξίζει."
            if verdict == CONSIDER else "Ορίστε υπεύθυνο για τον φάκελο της προσφοράς."
        ),
    })
    return actions


_ATHENS = ZoneInfo("Europe/Athens")
VERDICT_LABELS = {
    "GO": "ΣΥΜΜΕΤΟΧΗ",
    "WATCH": "ΠΑΡΑΚΟΛΟΥΘΗΣΗ", "CHECK_INVITATION": "ΕΛΕΓΧΟΣ ΠΡΟΣΚΛΗΣΗΣ",
    "GO_WITH_PARTNER": "ΣΥΜΜΕΤΟΧΗ ΜΕ ΣΥΝΕΡΓΑΤΗ",
    "CONSIDER": "ΧΡΕΙΑΖΕΤΑΙ ΣΚΕΨΗ",
    "SKIP": "ΟΧΙ",
}
CERTAINTY_LABELS = {"HIGH": "υψηλή", "MEDIUM": "μέτρια", "LOW": "χαμηλή"}


def _capitals(value: str) -> str:
    """Greek capitals carry no accent mark."""
    bare = unicodedata.normalize("NFD", value.upper()).replace("\u0301", "")
    return unicodedata.normalize("NFC", bare)


def _ascii(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value))
    return text.encode("ascii", "replace").decode("ascii")


def _basic_pdf(lines: Iterable[str]) -> bytes:
    """Dependency-free valid PDF fallback used in minimal worker images."""
    content_lines = ["BT", "/F1 10 Tf", "42 800 Td", "13 TL"]
    for line in lines:
        escaped = _ascii(line).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        content_lines.append(f"({escaped[:150]}) Tj")
        content_lines.append("T*")
    content_lines.append("ET")
    stream = "\n".join(content_lines).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    output = BytesIO()
    output.write(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(output.tell())
        output.write(f"{index} 0 obj\n".encode())
        output.write(obj)
        output.write(b"\nendobj\n")
    xref = output.tell()
    output.write(f"xref\n0 {len(objects) + 1}\n".encode())
    output.write(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.write(f"{offset:010d} 00000 n \n".encode())
    output.write(
        (
            f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref}\n%%EOF"
        ).encode()
    )
    return output.getvalue()


def _report_lines(report: dict[str, Any]) -> list[str]:
    verdict = report.get("verdict") or {}
    lines = [
        "ΠΡΟΣΦΟΡΑ: ΝΑΙ Η ΟΧΙ;",
        str(report.get("title") or "Διαγωνισμός"),
        f"{VERDICT_LABELS.get(str(verdict.get('verdict')), '-')}: {verdict.get('headline') or '-'}",
        f"Βεβαιότητα: {CERTAINTY_LABELS.get(str(verdict.get('certainty')), '-')}",
        f"Φορέας: {report.get('buyer_name') or '-'}",
        f"Προϋπολογισμός: {report.get('budget') or '-'} EUR",
        f"Προθεσμία: {report.get('deadline') or '-'}",
        f"Περιοχή: {', '.join(report.get('geography') or []) or '-'}",
    ]
    for answer in verdict.get("answers") or []:
        lines.extend(["", _capitals(str(answer["question"])), str(answer["answer"])])
    signals = report.get("bid_signals") or {}
    if signals:
        lines.extend([
            "",
            "ΤΑ ΣΤΟΙΧΕΙΑ",
            f"Ομάδα σύγκρισης: {signals.get('group', '-')}, {signals.get('group_size', 0)} αναθέσεις "
            f"από {signals.get('period_from', '-')}",
        ])
        lines.extend(f"- {signal['explanation']}" for signal in signals.get("signals") or [])
    for heading, key in (
        ("ΚΙΝΔΥΝΟΙ", "risks"),
        ("ΥΠΟΧΡΕΩΤΙΚΕΣ ΑΠΑΙΤΗΣΕΙΣ", "mandatory_requirements"),
        ("ΠΙΣΤΟΠΟΙΗΤΙΚΑ ΠΟΥ ΛΕΙΠΟΥΝ", "missing_certificates"),
        ("ΣΥΜΜΕΤΕΧΟΝΤΕΣ", "competitors"),
        ("ΕΠΟΜΕΝΕΣ ΕΝΕΡΓΕΙΕΣ", "next_actions"),
        ("ΕΠΙΣΗΜΑ ΕΓΓΡΑΦΑ", "evidence"),
    ):
        lines.extend(["", heading])
        for item in report.get(key) or []:
            if isinstance(item, dict):
                label = (
                    item.get("label")
                    or item.get("title")
                    or item.get("name")
                    or item.get("source_identifier")
                    or str(item)
                )
            else:
                label = item
            lines.append(f"- {label}")
    return lines


def render_bid_report_pdf(report: dict[str, Any]) -> bytes:
    lines = _report_lines(report)
    try:
        from fpdf import FPDF  # type: ignore[import-not-found]

        font_path = os.environ.get("PROCINTEL_PDF_FONT")
        candidates = [
            font_path,
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/dejavu/DejaVuSans.ttf",
        ]
        usable_font = next(
            (candidate for candidate in candidates if candidate and Path(candidate).exists()),
            None,
        )
        if usable_font is None:
            return _basic_pdf(lines)

        pdf = FPDF(format="A4")
        pdf.set_auto_page_break(auto=True, margin=16)
        pdf.add_font("Procintel", fname=usable_font)
        pdf.add_page()
        pdf.set_fill_color(21, 38, 48)
        pdf.rect(0, 0, 210, 31, style="F")
        pdf.set_text_color(255, 255, 255)
        pdf.set_font("Procintel", size=16)
        pdf.set_xy(15, 10)
        pdf.cell(0, 8, "Procintel  |  BID / NO-BID")
        pdf.set_xy(15, 36)
        pdf.set_text_color(30, 45, 53)
        pdf.set_font("Procintel", size=13)
        pdf.multi_cell(180, 7, str(report.get("title") or "Procurement opportunity"))
        pdf.ln(2)
        pdf.set_font("Procintel", size=9)
        for line in lines[2:]:
            if not line:
                pdf.ln(2)
                continue
            if line.isupper():
                pdf.set_text_color(53, 111, 94)
                pdf.set_font("Procintel", size=10)
                pdf.multi_cell(180, 6, line)
                pdf.set_text_color(55, 66, 73)
                pdf.set_font("Procintel", size=9)
            else:
                pdf.multi_cell(180, 5, line)
        rendered = pdf.output()
        return bytes(rendered)
    except Exception:
        return _basic_pdf(lines)
