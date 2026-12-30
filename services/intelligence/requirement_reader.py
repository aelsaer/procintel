"""Can the company bid? Read a tender's participation terms with the AI model
and compare them with what is known about the company.

The model sees only the pages most likely to hold the terms (selection
criteria, guarantees, deadline, lots), picked by plain word matching. It must
quote, word for word, the page each term comes from; a quote that cannot be
found on that page marks the term as unverified, so nobody relies on it
without looking. The comparison uses only the facts given about the company
(its ΓΕΜΗ record and the public contracts in the data, never its people);
anything else is left for the owner to confirm. The model never decides
alone whether the company can bid: it reads, the owner confirms.

Exclusion grounds (criminal record, tax and social security, insolvency) are
the same in every tender and are left out.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

import httpx
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from services.analytics.quality_gate import eligible_act_sql
from services.analytics.repeat_purchase import plain

from .llm import LlmConfig, generate_structured

# About 30 thousand tokens of Greek text: enough for the whole selection
# section (§2.2.4-2.2.8) of a 150-page notice in the trial.
PAGE_BUDGET_CHARS = 80_000
# The first pages hold the summary table: deadline, budget, lots.
FIRST_PAGES = 2
MAX_OUTPUT_TOKENS = 16_000

# Words that mark the pages with participation terms, and how much each counts.
_TERMS: tuple[tuple[str, int], ...] = (
    ("ΚΡΙΤΗΡΙΑ ΠΟΙΟΤΙΚΗΣ ΕΠΙΛΟΓΗΣ", 6), ("ΚΡΙΤΗΡΙΑ ΕΠΙΛΟΓΗΣ", 5), ("ΚΑΤΑΛΛΗΛΟΤΗΤΑ ΓΙΑ ΤΗΝ ΑΣΚΗΣΗ", 5),
    ("ΧΡΗΜΑΤΟΟΙΚΟΝΟΜΙΚΗ ΕΠΑΡΚΕΙΑ", 5), ("ΤΕΧΝΙΚΗ ΚΑΙ ΕΠΑΓΓΕΛΜΑΤΙΚΗ ΙΚΑΝΟΤΗΤΑ", 5),
    ("ΚΥΚΛΟ ΕΡΓΑΣΙΩΝ", 4), ("ΚΥΚΛΟΣ ΕΡΓΑΣΙΩΝ", 4), ("ΠΑΡΟΜΟΙ", 3), ("ΠΡΟΤΥΠΑ ΔΙΑΣΦΑΛΙΣΗΣ ΠΟΙΟΤΗΤΑΣ", 4),
    ("ISO", 3), ("ΕΓΓΥΗΣΗ ΣΥΜΜΕΤΟΧΗΣ", 4), ("ΕΓΓΥΗΤΙΚΗ ΕΠΙΣΤΟΛΗ ΣΥΜΜΕΤΟΧΗΣ", 4), ("ΚΑΛΗΣ ΕΚΤΕΛΕΣΗΣ", 2),
    ("ΣΤΗΡΙΞΗ ΣΤΗΝ ΙΚΑΝΟΤΗΤΑ", 3), ("ΕΝΩΣΕΙΣ ΟΙΚΟΝΟΜΙΚΩΝ ΦΟΡΕΩΝ", 2), ("ΕΠΑΓΓΕΛΜΑΤΙΚΟ ΜΗΤΡΩΟ", 3),
    ("ΕΠΑΓΓΕΛΜΑΤΙΚΩΝ Η ΕΜΠΟΡΙΚΩΝ ΜΗΤΡΩΩΝ", 3), ("ΟΜΑΔΑ ΕΡΓΟΥ", 3), ("ΑΣΦΑΛΙΣΗ ΕΠΑΓΓΕΛΜΑΤΙΚΗΣ", 2),
    ("ΚΑΤΑΛΗΚΤΙΚΗ ΗΜΕΡΟΜΗΝΙΑ", 2), ("ΚΡΙΤΗΡΙΟ ΑΝΑΘΕΣΗΣ", 2), ("ΑΠΟΔΕΙΚΤΙΚΑ ΜΕΣΑ", 2), ("ΕΜΠΕΙΡΙΑ", 1),
    # The lots and their values, which money terms may follow.
    ("ΑΝΑ ΤΜΗΜΑ", 3), ("ΤΜΗΜΑΤΑ", 1),
)

# What the company facts can rule out: its registry record (status, ΚΑΔ, years).
# They hold no turnover, certificates, staff or private work, and only recent
# public contracts, so a missing project is unknown, never a failed term.
CAN_BE_NOT_MET = frozenset({"REGISTRATION"})

KINDS = ("REGISTRATION", "TURNOVER", "EXPERIENCE", "CERTIFICATE", "STAFF", "GUARANTEE", "INSURANCE", "OTHER")
# The checklist's requirement types (and so what a partner can cover in the verdict).
REQUIREMENT_TYPE = {
    "REGISTRATION": "ELIGIBILITY", "TURNOVER": "FINANCIAL", "INSURANCE": "FINANCIAL", "GUARANTEE": "FINANCIAL",
    "EXPERIENCE": "TECHNICAL", "STAFF": "TECHNICAL", "CERTIFICATE": "CERTIFICATE", "OTHER": "ELIGIBILITY",
}

# How a money term's amount follows the lots a bidder chooses (services/product/lots.py).
LOT_RULES = ("NONE", "SAME", "SHARE", "PER_LOT_SUM", "PER_LOT")

SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "deadline", "award_criterion", "lots", "lot_list", "max_lots", "joint_bids", "participation_guarantee",
        "turnover", "requirements",
    ],
    "properties": {
        "deadline": {"type": ["string", "null"]},
        "award_criterion": {"type": ["string", "null"]},
        "lots": {"type": ["string", "null"]},
        "lot_list": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "title", "value_net", "value_gross", "source"],
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": ["string", "null"]},
                    "value_net": {"type": ["number", "null"]},
                    "value_gross": {"type": ["number", "null"]},
                    "source": {"type": "integer"},
                },
            },
        },
        "max_lots": {"type": ["integer", "null"]},
        "joint_bids": {"type": ["string", "null"]},
        "participation_guarantee": {"type": ["string", "null"]},
        "turnover": {"type": ["string", "null"]},
        "requirements": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "kind", "requirement", "threshold", "source", "quote", "company_status", "company_reason",
                    "reserved_to", "lots", "lot_rule", "lot_amounts",
                ],
                "properties": {
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "requirement": {"type": "string"},
                    "threshold": {"type": ["string", "null"]},
                    "source": {"type": "integer"},
                    "quote": {"type": "string"},
                    "company_status": {"type": "string", "enum": ["MET", "NOT_MET", "UNKNOWN"]},
                    "company_reason": {"type": "string"},
                    "reserved_to": {"type": ["string", "null"]},
                    "lots": {"type": "array", "items": {"type": "string"}},
                    "lot_rule": {"type": "string", "enum": list(LOT_RULES)},
                    "lot_amounts": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["lot", "amount"],
                            "properties": {"lot": {"type": "string"}, "amount": {"type": "number"}},
                        },
                    },
                },
            },
        },
    },
}

INSTRUCTIONS = """\
Διαβάζεις αποσπάσματα από τα έγγραφα ενός ελληνικού δημόσιου διαγωνισμού για λογαριασμό μιας μικρομεσαίας εταιρείας.

Βρες τους όρους που πρέπει να πληροί όποιος υποβάλει προσφορά:
- εγγραφή σε επαγγελματικό ή εμπορικό μητρώο (REGISTRATION)
- κύκλος εργασιών ή άλλα οικονομικά όρια (TURNOVER), ασφάλιση επαγγελματικής ευθύνης (INSURANCE)
- παρόμοια έργα ή εμπειρία, με πλήθος, αξία και περίοδο (EXPERIENCE)
- προσωπικό ή ομάδα έργου, με ρόλους και χρόνια εμπειρίας (STAFF)
- πιστοποιήσεις, π.χ. ISO (CERTIFICATE)
- εγγύηση συμμετοχής ή καλής εκτέλεσης, με ποσό ή ποσοστό (GUARANTEE)
- άλλο υποχρεωτικό όρο συμμετοχής (OTHER)
- όρο που μόνο μία συγκεκριμένη εταιρεία μπορεί να πληροί (OTHER): να είναι ο κατασκευαστής ή ο κάτοχος των δικαιωμάτων ενός ονομαστικά αναφερόμενου λογισμικού ή προϊόντος, ο αποκλειστικός αντιπρόσωπός του, ή να έχει ήδη αναπτύξει ή να συντηρεί το συγκεκριμένο σύστημα του φορέα, ή ονομαστικό προϊόν χωρίς «ή ισοδύναμο»

Παράλειψε τους λόγους αποκλεισμού που ισχύουν σε κάθε διαγωνισμό (ποινικό μητρώο, φορολογική και ασφαλιστική ενημερότητα, πτώχευση, σύγκρουση συμφερόντων), τις τεχνικές προδιαγραφές του αντικειμένου και τους τυπικούς όρους υποβολής (γλώσσα, ηλεκτρονική υπογραφή, ισχύς προσφοράς, τρόπος υποβολής, τιμολόγηση). Το αν επιτρέπονται ενώσεις ή στήριξη σε τρίτους γράφεται στο joint_bids, όχι στους όρους.

Μία γραμμή για κάθε πιστοποίηση και για κάθε κριτήριο εμπειρίας. Την ομάδα έργου γράψε σε μία γραμμή STAFF που απαριθμεί τους ρόλους με τα ελάχιστα έτη εμπειρίας.

Για κάθε όρο:
- requirement: ο όρος σε μία απλή πρόταση· αν ισχύει μόνο για ένα τμήμα, γράψε ποιο.
- threshold: το όριο με αριθμούς, αν υπάρχει (π.χ. «μέσος ετήσιος κύκλος εργασιών 2022–2024 ≥ 300.000 €»), αλλιώς null.
- source: ο αριθμός Σ του αποσπάσματος όπου γράφεται.
- quote: μία συνεχόμενη φράση έως 200 χαρακτήρες, αντιγραμμένη αυτούσια από εκείνο το απόσπασμα, χωρίς αποσιωπητικά.
- company_status: σύγκρινε με τα στοιχεία της εταιρείας. MET μόνο αν τα στοιχεία το αποδεικνύουν· NOT_MET μόνο αν τα στοιχεία το αποκλείουν· σε κάθε άλλη περίπτωση UNKNOWN. Οι συμβάσεις της εταιρείας που σου δίνονται είναι μόνο οι πρόσφατες δημόσιες· αν λείπει ένα έργο από αυτές, η κατάσταση είναι UNKNOWN.
- company_reason: μία πρόταση με το στοιχείο της εταιρείας που χρησιμοποίησες, ή τι πρέπει να επιβεβαιώσει ο ιδιοκτήτης.
- reserved_to: μόνο για όρο που μόνο μία εταιρεία μπορεί να πληροί, το όνομα της εταιρείας ή του προϊόντος όπως γράφεται (π.χ. «κάτοχος των δικαιωμάτων του λογισμικού Χ» → «Χ»)· αλλιώς null. null και όταν ο όρος δέχεται «ή ισοδύναμο» ή οποιονδήποτε εξουσιοδοτημένο συνεργάτη.

Γράψε μόνο όρους που υπάρχουν στα αποσπάσματα. Μην επινοείς όρια ή αριθμούς.
deadline (ημερομηνία και ώρα λήξης προσφορών), award_criterion, lots (τμήματα), joint_bids (αν επιτρέπονται ενώσεις ή στήριξη σε ικανότητες τρίτων): από τα αποσπάσματα, αλλιώς null.
participation_guarantee: το ποσό ή το ποσοστό της εγγύησης συμμετοχής· turnover: ο ελάχιστος κύκλος εργασιών με τα έτη. Ψάξε τα πάντα στα αποσπάσματα· null μόνο αν δεν ζητούνται. Αν ζητούνται, γράψε τα και στους όρους.

Τμήματα (ή ομάδες, παρτίδες):
- lot_list: αν ο διαγωνισμός χωρίζεται σε δύο ή περισσότερα τμήματα, ένα στοιχείο για καθένα: id ο αριθμός ή το γράμμα του όπως γράφεται (π.χ. «1», «Α»), title ο τίτλος του, value_net και value_gross η εκτιμώμενη αξία του χωρίς και με ΦΠΑ σε ευρώ, ακριβώς όπως γράφονται (null όποια δεν γράφεται· ψάξε σε όλα τα αποσπάσματα, συχνά σε πίνακα τμημάτων ή στον προϋπολογισμό), source ο αριθμός Σ όπου γράφεται η αξία. Κενό αν δεν υπάρχουν τμήματα ή υπάρχει μόνο ένα.
- max_lots: ο μέγιστος αριθμός τμημάτων για τα οποία ένας προσφέρων μπορεί να δώσει προσφορά, αν γράφεται· αλλιώς null.
Σε κάθε όρο:
- lots: τα id των τμημάτων στα οποία ισχύει ο όρος· κενό αν ισχύει για όλα ή δεν υπάρχουν τμήματα.
- lot_rule: μόνο για κύκλο εργασιών (TURNOVER), εγγύηση συμμετοχής (GUARANTEE) και ασφάλιση (INSURANCE) όταν υπάρχουν τμήματα, πώς αλλάζει το όριο με τα τμήματα που επιλέγει ο προσφέρων: SAME (το ίδιο ποσό όσα τμήματα κι αν επιλέξει), SHARE (ποσοστό ή πολλαπλάσιο της αξίας του τμήματος ή των τμημάτων που επιλέγει, π.χ. «100% του προϋπολογισμού του τμήματος», «2% της εκτιμώμενης αξίας του/των τμήματος/ων»), PER_LOT_SUM (ποσό για κάθε τμήμα που προστίθεται όταν επιλέγει περισσότερα), PER_LOT (ποσό για κάθε τμήμα, χωρίς να λέει τι ισχύει για περισσότερα). NONE για κάθε άλλο όρο ή όταν δεν υπάρχουν τμήματα.
- lot_amounts: για PER_LOT_SUM και PER_LOT, το ποσό κάθε τμήματος (lot το id του, amount σε ευρώ όπως γράφεται)· αλλιώς κενό. Όταν ο ίδιος όρος δίνει διαφορετικό ποσό ανά τμήμα, γράψε έναν όρο με όλα τα ποσά στο lot_amounts και quote που τα περιέχει, όχι έναν όρο για κάθε τμήμα.
Γράψε στα ελληνικά."""


@dataclass(frozen=True)
class Page:
    document_id: str
    page_number: int
    text: str
    document_title: str | None = None


@dataclass
class ReadRequirement:
    kind: str
    requirement: str
    threshold: str | None
    document_id: str | None
    page_number: int | None
    quote: str
    quote_found: str  # EXACT, CLOSE or MISSING
    company_status: str
    company_reason: str
    document_title: str | None = None
    # The one company or product only whose holder can meet the term; kept
    # only when the quote was found on its page.
    reserved_to: str | None = None
    # The lots it applies to (none: all), and for a money term how its amount
    # follows the lots chosen, with each lot's amount when printed on its page.
    lots: list[str] = field(default_factory=list)
    lot_rule: str = "NONE"
    lot_amounts: list[dict[str, Any]] = field(default_factory=list)

    @property
    def requirement_type(self) -> str:
        return REQUIREMENT_TYPE.get(self.kind, "ELIGIBILITY")


@dataclass
class ReadResult:
    process_id: str
    status: str  # READ, NO_DOCUMENTS, NO_MODEL
    documents_key: str = ""
    pages_total: int = 0
    pages_read: int = 0
    deadline: str | None = None
    award_criterion: str | None = None
    lots: str | None = None
    # Two or more lots: id, title, value_net, value_gross (None unless printed
    # on the page the model cited), document_id, page_number.
    lot_list: list[dict[str, Any]] = field(default_factory=list)
    max_lots: int | None = None
    joint_bids: str | None = None
    participation_guarantee: str | None = None
    turnover: str | None = None
    requirements: list[ReadRequirement] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    model: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


# A contents line: a heading, dot leaders, a page number.
_CONTENTS_LINE = re.compile(r"(?:\.{5,}|…{2,}|(?:\. ){4,})\s*\d{1,3}\s*$", re.M)
# The end of a page, where a term may run on to the next page.
PAGE_TAIL_CHARS = 800


def is_contents_page(text: str) -> bool:
    """A table of contents lists every heading, so it would outscore the
    pages it points to while holding none of the terms."""
    return len(_CONTENTS_LINE.findall(text)) >= 5


def page_score(text: str) -> int:
    if is_contents_page(text):
        return 0
    upper = plain(text)
    return sum(weight * upper.count(term) for term, weight in _TERMS)


def select_pages(pages: list[Page], budget: int = PAGE_BUDGET_CHARS) -> list[Page]:
    """The first pages of each document and the pages that score highest, in
    reading order, within the budget. The page after a chosen page comes too
    when it scores itself or when a term sits at the end of the chosen page
    (terms run across pages)."""
    order = {(page.document_id, page.page_number): index for index, page in enumerate(pages)}
    chosen: list[int] = []
    used = 0

    def take(index: int) -> None:
        nonlocal used
        if index in chosen or index >= len(pages):
            return
        size = len(pages[index].text)
        if used + size > budget and chosen:
            return
        chosen.append(index)
        used += size

    for page in pages:
        if page.page_number <= FIRST_PAGES:
            take(order[(page.document_id, page.page_number)])
    scored = sorted(
        ((page_score(page.text), index) for index, page in enumerate(pages)), key=lambda item: (-item[0], item[1]),
    )
    for score, index in scored:
        if score <= 0 or used >= budget:
            break
        take(index)
        following = index + 1
        if (
            following < len(pages)
            and pages[following].document_id == pages[index].document_id
            and (page_score(pages[following].text) > 0 or page_score(pages[index].text[-PAGE_TAIL_CHARS:]) > 0)
        ):
            take(following)
    return [pages[index] for index in sorted(chosen)]


_NON_WORD = re.compile(r"[^0-9A-ZΑ-Ω]+")


def _flat(text: str) -> str:
    return _NON_WORD.sub(" ", plain(text)).strip()


_ELLIPSIS = re.compile(r"\.{3,}|…")


def quote_found(quote: str, page_text: str) -> str:
    """EXACT when the quote is on the page (ignoring accents, case, punctuation
    and line breaks), or when every piece of a quote shortened with "..." is;
    CLOSE when 80% of its words are; MISSING otherwise."""
    flat_quote, flat_page = _flat(quote), _flat(page_text)
    if not flat_quote:
        return "MISSING"
    if flat_quote in flat_page:
        return "EXACT"
    pieces = [_flat(piece) for piece in _ELLIPSIS.split(quote)]
    pieces = [piece for piece in pieces if piece]
    if len(pieces) > 1 and all(piece in flat_page for piece in pieces):
        return "EXACT"
    words = [word for word in flat_quote.split() if len(word) >= 3]
    page_words = set(flat_page.split())
    if words and sum(word in page_words for word in words) / len(words) >= 0.8:
        return "CLOSE"
    return "MISSING"


# --- what is known about the company ----------------------------------------

_REGISTRY = sa.text(
    """
    SELECT official_name, trade_name, legal_form, company_status, gemi_registration_date, city, kad_details
    FROM entity_company_snapshots
    WHERE entity_id = ANY(CAST(:own_ids AS UUID[])) AND is_current
    ORDER BY observed_at DESC LIMIT 1
    """
)

_CONTRACTS = sa.text(
    f"""
    SELECT DISTINCT ON (a.process_id) a.process_id, a.act_type, a.submission_date AS signed_on, a.title,
           COALESCE(a.amount_net, a.amount_gross) AS amount, buyer.canonical_name AS buyer_name, a.procedure_type
    FROM act_parties party
    JOIN procurement_acts a ON a.id = party.act_id
    JOIN procurement_processes process ON process.id = a.process_id
    LEFT JOIN entities buyer ON buyer.id = process.buyer_entity_id
    WHERE party.entity_id = ANY(CAST(:own_ids AS UUID[])) AND party.party_role IN ('SUPPLIER', 'CONTRACTOR')
      AND a.act_type IN ('AWARD', 'CONTRACT') AND {eligible_act_sql("a")}
    ORDER BY a.process_id, (a.act_type = 'CONTRACT') DESC, a.submission_date DESC
    """
)


_TURNOVER = sa.text(
    """
    SELECT DISTINCT ON (fiscal_year) fiscal_year, turnover
    FROM company_financials
    WHERE entity_id = ANY(CAST(:own_ids AS UUID[])) AND turnover IS NOT NULL
    ORDER BY fiscal_year DESC, statement_year DESC
    """
)


def turnover_lines(years: list[Any]) -> list[str]:
    """Turnover per year from the filed statements, and the average of the
    last three years, the figure tenders usually set a minimum for."""
    if not years:
        return []
    years = sorted(years, key=lambda row: row["fiscal_year"], reverse=True)
    line = "Κύκλος εργασιών από τους ισολογισμούς στο ΓΕΜΗ: " + ", ".join(
        f"{row['fiscal_year']}: {_euros(row['turnover'])}" for row in years[:5]
    ) + "."
    last_three = years[:3]
    consecutive = [row["fiscal_year"] for row in last_three] == list(
        range(last_three[0]["fiscal_year"], last_three[0]["fiscal_year"] - 3, -1))
    if len(last_three) == 3 and consecutive:
        average = sum(float(row["turnover"]) for row in last_three) / 3
        line += (f" Μέσος όρος {last_three[-1]['fiscal_year']}–{last_three[0]['fiscal_year']}: {_euros(average)}.")
    return [line]


def _euros(value: Any) -> str:
    return f"{float(value):,.0f}".replace(",", ".") + " €"


def _certificate_lines(certificates: list[dict[str, Any]], today: date) -> list[str]:
    valid = [item for item in certificates if not item.get("expires_at") or item["expires_at"] >= today]
    if not valid:
        return []
    return ["Πιστοποιήσεις που έχει καταχωρίσει η εταιρεία (σε ισχύ):"] + [
        f"- {item['title']} ({item.get('certificate_type') or 'τύπος άγνωστος'})"
        + (f", λήγει {item['expires_at']:%d/%m/%Y}" if item.get("expires_at") else "")
        for item in valid
    ]


async def company_facts(
    conn: AsyncConnection, own_ids: list[str], *, today: date, certificates: list[dict[str, Any]] | None = None,
) -> str:
    """A short, people-free fact sheet: registry record, public contracts,
    turnover from the filed statements and the certificates the workspace
    has entered."""
    certificate_lines = _certificate_lines(certificates or [], today)
    if not own_ids:
        return "\n".join(
            ["Δεν έχει δηλωθεί η εταιρεία· όλοι οι όροι εκτός από τις πιστοποιήσεις είναι UNKNOWN."] + certificate_lines
        )
    lines: list[str] = []
    registry = (await conn.execute(_REGISTRY, {"own_ids": own_ids})).mappings().first()
    if registry is not None:
        name = registry["trade_name"] or registry["official_name"]
        since = registry["gemi_registration_date"]
        years = f", {today.year - since.year - ((today.month, today.day) < (since.month, since.day))} έτη" if since else ""
        lines.append(
            f"Εταιρεία: {name} ({registry['legal_form'] or 'νομική μορφή άγνωστη'}), κατάσταση ΓΕΜΗ: "
            f"{registry['company_status'] or 'άγνωστη'}, εγγεγραμμένη στο ΓΕΜΗ από {since or 'άγνωστη ημερομηνία'}{years}, "
            f"έδρα {registry['city'] or 'άγνωστη'}."
        )
        activities = [
            f"{item.get('code')} {item.get('description')}" + (" (κύρια)" if item.get("type") == "Κύρια" else "")
            for item in (registry["kad_details"] or []) if not item.get("valid_to")
        ]
        if activities:
            lines.append("Δραστηριότητες (ΚΑΔ): " + "; ".join(activities) + ".")
    contracts = (await conn.execute(_CONTRACTS, {"own_ids": own_ids})).mappings().all()
    if contracts:
        lines.append("Δημόσιες συμβάσεις και αναθέσεις στα δεδομένα (από 07/2025):")
        for row in sorted(contracts, key=lambda item: item["signed_on"] or date.min, reverse=True)[:20]:
            amount = _euros(row["amount"]) + " χωρίς ΦΠΑ" if row["amount"] else "ποσό άγνωστο"
            lines.append(
                f"- {row['signed_on']:%d/%m/%Y}, {row['buyer_name'] or 'άγνωστος φορέας'}: «{row['title']}», {amount}, "
                f"{row['procedure_type'] or 'διαδικασία άγνωστη'}."
            )
    else:
        lines.append("Καμία δημόσια σύμβαση στα δεδομένα από 07/2025.")
    turnover = turnover_lines((await conn.execute(_TURNOVER, {"own_ids": own_ids})).mappings().all())
    lines.extend(turnover)
    lines.extend(certificate_lines)
    unknown = ("" if turnover else "κύκλος εργασιών, ") + (
        "άλλες πιστοποιήσεις, " if certificate_lines else "πιστοποιήσεις (ISO κ.λπ.), ")
    lines.append(f"Δεν είναι γνωστά: {unknown}προσωπικό, ασφάλιση, συμβάσεις με ιδιώτες ή πριν από 07/2025.")
    return "\n".join(lines)


# --- reading -----------------------------------------------------------------

_PAGES = sa.text(
    """
    SELECT DISTINCT page.document_id, page.page_number, page.text, document.title AS document_title
    FROM procurement_acts a
    JOIN document_act_links link ON link.act_id = a.id
    JOIN documents document ON document.id = link.document_id
    JOIN document_pages page ON page.document_id = document.id
    WHERE a.process_id = CAST(:process_id AS UUID) AND a.is_current AND length(page.text) > 20
    ORDER BY page.document_id, page.page_number
    """
)


async def load_pages(conn: AsyncConnection, process_id: uuid.UUID) -> list[Page]:
    rows = (await conn.execute(_PAGES, {"process_id": str(process_id)})).mappings().all()
    return [Page(str(row["document_id"]), int(row["page_number"]), row["text"], row["document_title"]) for row in rows]


def _input_text(title: str | None, facts: str, pages: list[Page]) -> str:
    excerpts = "\n\n".join(
        f"[Σ{index}] έγγραφο «{page.document_title or 'χωρίς τίτλο'}», σελίδα {page.page_number}\n{page.text.strip()}"
        for index, page in enumerate(pages, start=1)
    )
    return f"Διαγωνισμός: {title or 'χωρίς τίτλο'}\n\nΣτοιχεία της εταιρείας:\n{facts}\n\nΑποσπάσματα:\n\n{excerpts}"


def documents_key(pages: list[Page]) -> str:
    """Which documents were there to read, and how many pages each had: a new
    or re-extracted document changes it."""
    counts: dict[str, int] = {}
    for page in pages:
        counts[page.document_id] = counts.get(page.document_id, 0) + 1
    return ",".join(f"{document}:{count}" for document, count in sorted(counts.items()))


async def read_requirements(
    conn: AsyncConnection, http_client: httpx.AsyncClient, *, process_id: uuid.UUID, title: str | None,
    own_ids: list[str], today: date, config: LlmConfig | None = None, reasoning_effort: str | None = "low",
    certificates: list[dict[str, Any]] | None = None,
) -> ReadResult:
    pages = await load_pages(conn, process_id)
    result = ReadResult(
        process_id=str(process_id), status="NO_DOCUMENTS", pages_total=len(pages), documents_key=documents_key(pages),
    )
    if not pages:
        return result
    chosen = select_pages(pages)
    result.pages_read = len(chosen)
    facts = await company_facts(conn, own_ids, today=today, certificates=certificates)
    answer = await generate_structured(
        http_client, instructions=INSTRUCTIONS, input_text=_input_text(title, facts, chosen),
        schema_name="tender_requirements", schema=SCHEMA, config=config, max_output_tokens=MAX_OUTPUT_TOKENS,
        reasoning_effort=reasoning_effort,
    )
    if answer is None:
        result.status = "NO_MODEL"
        return result
    data = json.loads(answer.text)
    result.status = "READ"
    result.input_tokens, result.output_tokens, result.model = answer.input_tokens, answer.output_tokens, answer.model
    for key in ("deadline", "award_criterion", "lots", "joint_bids", "participation_guarantee", "turnover"):
        setattr(result, key, data.get(key))
    result.lot_list = _checked_lots(data.get("lot_list") or [], chosen)
    max_lots = data.get("max_lots")
    result.max_lots = max_lots if isinstance(max_lots, int) and max_lots >= 1 and result.lot_list else None
    for item in data.get("requirements") or []:
        source = item.get("source")
        index = source - 1 if isinstance(source, int) and 1 <= source <= len(chosen) else None
        page = chosen[index] if index is not None else None
        status = item["company_status"]
        if status == "NOT_MET" and item["kind"] not in CAN_BE_NOT_MET:
            status = "UNKNOWN"
        found = quote_found(item["quote"], _with_next_page(chosen, index)) if index is not None else "MISSING"
        if found != "EXACT":
            status = "UNKNOWN"
        reserved = (item.get("reserved_to") or "").strip() or None
        rule = item.get("lot_rule") if item.get("lot_rule") in LOT_RULES else "NONE"
        if not result.lot_list or item["kind"] not in LOT_KINDS:
            rule = "NONE"
        shown = _with_next_page(chosen, index) if index is not None else ""
        result.requirements.append(ReadRequirement(
            kind=item["kind"], requirement=item["requirement"], threshold=item.get("threshold"),
            document_id=page.document_id if page else None, page_number=page.page_number if page else None,
            quote=item["quote"], quote_found=found,
            company_status=status, company_reason=item["company_reason"],
            document_title=page.document_title if page else None,
            reserved_to=reserved if found == "EXACT" else None,
            lots=[str(lot).strip() for lot in item.get("lots") or [] if str(lot).strip()] if result.lot_list else [],
            lot_rule=rule,
            # An amount counts only when the cited page prints it.
            lot_amounts=[
                {"lot": str(entry["lot"]).strip(), "amount": entry["amount"]}
                for entry in item.get("lot_amounts") or []
                if rule in ("PER_LOT_SUM", "PER_LOT") and found == "EXACT" and _printed(entry.get("amount"), shown)
            ],
        ))
    return result


# The money terms whose amount may follow the lots chosen.
LOT_KINDS = frozenset({"TURNOVER", "GUARANTEE", "INSURANCE"})


def _printed(amount: Any, text: str) -> bool:
    """The amount appears on the page, up to its cents."""
    from services.product.fact_check import numbers_on_page

    if not isinstance(amount, (int, float)) or isinstance(amount, bool) or amount <= 0:
        return False
    value = round(float(amount), 2)
    return any(abs(float(number) - value) < 0.01 for number in numbers_on_page(text))


def _checked_lots(lots: list[dict[str, Any]], chosen: list[Page]) -> list[dict[str, Any]]:
    """The lots as the model listed them, each value kept only when a page it
    read prints it: the page it cites, else another one (a table of lots is
    often pages away from where the lots are named). One lot is no choice: an
    empty list."""
    from services.product.fact_check import numbers_on_page

    numbers: dict[int, frozenset] = {}

    def page_with(amount: Any, cited: int | None) -> int | None:
        if not isinstance(amount, (int, float)) or isinstance(amount, bool) or amount <= 0:
            return None
        order = ([cited] + ([cited + 1] if cited + 1 < len(chosen) else []) if cited is not None else [])
        for index in order + [i for i in range(len(chosen)) if i not in order]:
            if index not in numbers:
                numbers[index] = numbers_on_page(chosen[index].text)
            if any(abs(float(number) - round(float(amount), 2)) < 0.01 for number in numbers[index]):
                return index
        return None

    checked = []
    for lot in lots:
        source = lot.get("source")
        cited = source - 1 if isinstance(source, int) and 1 <= source <= len(chosen) else None
        lot_id = str(lot.get("id") or "").strip()
        if not lot_id:
            continue
        net_page, gross_page = page_with(lot.get("value_net"), cited), page_with(lot.get("value_gross"), cited)
        found = next((index for index in (net_page, gross_page, cited) if index is not None), None)
        checked.append({
            "id": lot_id, "title": (lot.get("title") or "").strip() or None,
            "value_net": lot.get("value_net") if net_page is not None else None,
            "value_gross": lot.get("value_gross") if gross_page is not None else None,
            "document_id": chosen[found].document_id if found is not None else None,
            "page_number": chosen[found].page_number if found is not None else None,
        })
    return checked if len(checked) >= 2 else []


def _with_next_page(chosen: list[Page], index: int) -> str:
    """The cited page and, when it was read too, the page after it: a quote
    may run over the page break."""
    page = chosen[index]
    following = chosen[index + 1] if index + 1 < len(chosen) else None
    if following and following.document_id == page.document_id and following.page_number == page.page_number + 1:
        return f"{page.text}\n{following.text}"
    return page.text


# --- the reading as a checklist ----------------------------------------------

# How each kind reads in the owner's checklist, and which matter most when
# naming what to confirm (a guarantee is a cost, not a capability).
KIND_LABEL = {
    "REGISTRATION": "Εγγραφή σε μητρώο", "TURNOVER": "Κύκλος εργασιών", "EXPERIENCE": "Εμπειρία",
    "CERTIFICATE": "Πιστοποίηση", "STAFF": "Ομάδα έργου", "GUARANTEE": "Εγγύηση", "INSURANCE": "Ασφάλιση",
    "OTHER": "Όρος",
}
CONFIRM_ORDER = ("TURNOVER", "CERTIFICATE", "EXPERIENCE", "STAFF", "INSURANCE", "REGISTRATION", "OTHER")
TITLE_CHARS = 140
_STANDARD = re.compile(r"\bISO(?:/IEC)?\s?\d{4,5}(?:-\d+)?(?::\d{4})?|\bEN\s?\d{3,5}(?:-\d+)?", re.I)
AI_READING = "AI_READING"


def short_title(item: dict[str, Any]) -> str:
    """ "Κύκλος εργασιών: ≥ 100% της αξίας", "ISO 27001:2022" """
    kind = item.get("kind") or "OTHER"
    if kind == "CERTIFICATE":
        standard = _STANDARD.search(f"{item.get('requirement') or ''} {item.get('threshold') or ''}")
        if standard:
            return standard.group(0)
    text = f"{KIND_LABEL.get(kind, 'Όρος')}: {item['threshold']}" if item.get("threshold") else item["requirement"]
    return _clip(text, TITLE_CHARS)


def checklist_items(result: dict[str, Any]) -> list[dict[str, Any]]:
    """A stored reading as the verdict's checklist: every term mandatory and
    unconfirmed, except what the company facts prove. The model's "not met"
    stays a remark for the owner; it never rules the company out alone."""
    items = []
    for index, item in enumerate(result.get("requirements") or []):
        sourced = (item.get("quote_found") == "EXACT" and item.get("document_id")
                   and item.get("page_number") and (item.get("quote") or "").strip())
        items.append({
            "id": f"ai-{index}",
            "kind": item.get("kind"),
            "requirement_type": item.get("requirement_type") or REQUIREMENT_TYPE.get(item.get("kind"), "ELIGIBILITY"),
            "title": short_title(item),
            "description": item.get("requirement"),
            "threshold": item.get("threshold"),
            "status": "MET" if sourced and item.get("company_status") == "MET" else "UNREVIEWED",
            "mandatory": True,
            "evidence_document_id": item.get("document_id"),
            "evidence_page": item.get("page_number"),
            "source_excerpt": item.get("quote"),
            "has_certificate": False,
            "source": AI_READING,
            "reserved_to": item.get("reserved_to") if sourced else None,
            "lots": list(item.get("lots") or []),
            "lot_rule": item.get("lot_rule") or "NONE",
            "lot_amounts": list(item.get("lot_amounts") or []),
        })
    return items


# A term named inside a verdict sentence is cut shorter than in the checklist.
CONFIRM_CHARS = 90


def _clip(text: str, chars: int) -> str:
    """Shorten to chars, ending on a whole word when one ends near the cut."""
    if len(text) <= chars:
        return text
    cut = text[: chars - 1]
    space = cut.rfind(" ")
    if space >= chars * 2 // 3:
        cut = cut[:space]
    return cut.rstrip(" ,.;:…/(-") + "…"


def to_confirm(requirements: list[dict[str, Any]], *, chars: int = CONFIRM_CHARS) -> list[str]:
    """The read terms still to confirm, the ones that decide most first. Within
    a kind, short titles first: a threshold or a standard reads better in one
    sentence than a whole term."""
    rank = {kind: index for index, kind in enumerate(CONFIRM_ORDER)}
    open_items = [
        item for item in requirements
        if item.get("source") == AI_READING and item.get("status") == "UNREVIEWED" and item.get("kind") in rank
    ]
    ordered = sorted(open_items, key=lambda item: (rank[item["kind"]], len(str(item["title"])) > 40))
    return [_clip(str(item["title"]), chars) for item in ordered]
