"""The same proof rules apply on write, read and after renewals."""

from datetime import date
from decimal import Decimal
import re
import unicodedata


def normalized(text):
    return "".join(
        c
        for c in unicodedata.normalize("NFD", str(text).upper())
        if not unicodedata.combining(c)
    )


def infer_rule(term):
    text = normalized(
        " ".join(
            str(term.get(k) or "") for k in ("title", "description", "source_excerpt")
        )
    )
    special = [
        ("TURNOVER", r"TURNOVER|ΚΥΚΛΟ[ΣΥ]? ΕΡΓΑΣΙ"),
        ("GUARANTEE", r"GUARANTEE|ΕΓΓΥΗΤΙΚ|ΕΓΓΥΗΣ"),
        ("INSURANCE", r"INSURANCE|ΑΣΦΑΛΙΣΤΗΡΙ"),
        ("CERTIFICATE", r"\bISO\b|ΠΙΣΤΟΠΟΙΗΣ"),
        ("STAFF", r"STAFF|ΟΜΑΔΑ ΕΡΓΟΥ|ΠΡΟΣΩΠΙΚΟ"),
        ("REFERENCE", r"EXPERIENCE|REFERENCE|ΕΜΠΕΙΡΙ|ΣΥΝΑΦΗ ΕΡΓ"),
        ("EQUIPMENT", r"EQUIPMENT|ΕΞΟΠΛΙΣΜ"),
        ("REGISTRATION", r"REGISTRATION|ΜΗΤΡΩ|ΓΕΜΗ"),
    ]
    kind = term.get("kind")
    if kind == "EXPERIENCE":
        kind = "REFERENCE"
    if not kind or kind == "OTHER":
        kind = next((k for k, p in special if re.search(p, text)), None)
    categories = {
        "FINANCIAL": ["TURNOVER", "INSURANCE", "GUARANTEE"],
        "CERTIFICATE": ["CERTIFICATE"],
        "TECHNICAL": ["REFERENCE", "STAFF", "EQUIPMENT"],
        "LEGAL": ["REGISTRATION", "DECLARATION"],
        "ELIGIBILITY": ["REGISTRATION", "DECLARATION"],
        "DELIVERABLE": ["REFERENCE", "DECLARATION", "EQUIPMENT"],
        "DEADLINE": ["DECLARATION"],
        "OTHER": ["REFERENCE", "OTHER", "DECLARATION"],
    }.get(term.get("requirement_type"), ["OTHER"])
    if term.get("requirement_type") == "CERTIFICATE":
        kind = "CERTIFICATE"
    if kind:
        categories = [kind]
    standards = re.findall(r"ISO(?:/IEC)?\s*([0-9]{4,5})", text)
    number = None
    if (
        kind in {"TURNOVER", "GUARANTEE", "INSURANCE"}
        or term.get("requirement_type") == "FINANCIAL"
    ):
        # Explicit currency only. Ambiguous clauses still require a declared threshold.
        money = re.findall(
            r"(?:€|EUR\s*)\s*(\d+(?:[.,]\d+)*)([MK]?)|(\d+(?:[.,]\d+)*)\s*(?:€|EUR|ΕΥΡΩ)",
            text,
        )
        if money:
            nums = []
            for pre, suffix, post in money:
                v = re.sub(r"[.,](?=\d{3}(?:[.,]|$))", "", pre or post).replace(
                    ",", "."
                )
                if v.count(".") <= 1:
                    nums.append(Decimal(v) * {"M": 1000000, "K": 1000, "": 1}[suffix])
            if nums:
                number = max(nums)
    count = re.search(
        r"(\d{1,3})\s+(?:YEARS|ΕΤΗ|ΧΡΗΣΕΙΣ|REFERENCES|PROJECTS|ΕΡΓΑ\b|ΣΥΜΒΑΣΕΙΣ|ΑΤΟΜΑ|ΣΤΕΛΕΧΗ)",
        text,
    )
    return dict(
        categories=categories,
        minimum=str(number) if number is not None else None,
        count=max(1, int(count[1])) if count else 1,
        standards=sorted(set(standards)),
    )


def proof_problem(term, review, proofs):
    rule = infer_rule(term)
    if not proofs or any(not p.get("valid") for p in proofs):
        return "Λείπει τεκμήριο σε ισχύ μέχρι την προθεσμία."
    if any(p.get("category") not in rule["categories"] for p in proofs):
        return "Απαιτείται τεκμήριο τύπου " + " / ".join(rule["categories"])
    if len({p["category"] for p in proofs}) > 1:
        return "Συνδυάστε μόνο ομοειδή τεκμήρια."
    if term.get("requirement_type") in {"LEGAL", "ELIGIBILITY"} and any(
        p.get("partner_id") for p in proofs
    ):
        return "Απαιτείται τεκμήριο της ίδιας της εταιρείας."
    if len({p.get("partner_id") for p in proofs}) > 1:
        return "Απαιτείται ενιαία πηγή εταιρικής ικανότητας."
    category = proofs[0]["category"]
    if review.get("required_role") and any(
        normalized(p.get("role") or "") != normalized(review["required_role"])
        for p in proofs
    ):
        return "Δεν τεκμηριώνεται ο απαιτούμενος ρόλος."
    if category == "STAFF" and not review.get("hours"):
        return "Δηλώστε απαιτούμενες ώρες προσωπικού."
    if (
        category == "REFERENCE"
        and rule["categories"] == ["REFERENCE"]
        and any(not p.get("completed_on") or not p.get("role") for p in proofs)
    ):
        return "Δηλώστε ημερομηνία παραλαβής και ρόλο για κάθε έργο."
    if len(proofs) < max(rule["count"], review.get("required_count", 1)):
        return "Λείπουν ανεξάρτητα τεκμήρια."
    if (
        category != "TURNOVER"
        and len(proofs) > 1
        and len({normalized(p.get("source", "")).strip() for p in proofs})
        != len(proofs)
    ):
        return "Ελέγξτε διπλοκαταχώριση πηγών."
    provided = normalized(
        " ".join(p.get("title", "") + " " + p.get("value", "") for p in proofs)
    )
    if any(
        not re.search(r"ISO(?:/IEC)?\s*" + n + r"\b", provided)
        for n in rule["standards"]
    ):
        return "Ελέγξτε το απαιτούμενο πρότυπο ISO."
    if (
        category in {"TURNOVER", "GUARANTEE", "INSURANCE"}
        and review.get("minimum_eur") is None
    ):
        return "Καταχωρίστε το απαιτούμενο όριο σε ευρώ από τον όρο."
    threshold = max(
        Decimal(str(review.get("minimum_eur") or 0)), Decimal(rule["minimum"] or 0)
    )
    if category in {"TURNOVER", "GUARANTEE", "INSURANCE"} or threshold:
        if any(p.get("amount_eur") is None for p in proofs):
            return "Χρειάζεται τεκμηριωμένο ποσό σε ευρώ."
        amounts = [Decimal(str(p["amount_eur"])) for p in proofs]
        if category == "TURNOVER":
            periods = {p.get("period_year") for p in proofs}
            end = review.get("through_year")
            if (
                not end
                or end > date.today().year
                or periods != set(range(end - len(proofs) + 1, end + 1))
            ):
                return "Απαιτούνται διαδοχικά οικονομικά έτη έως το δηλωμένο έτος."
        amount = (
            sum(amounts) / len(amounts)
            if review.get("basis") == "AVERAGE" and category == "TURNOVER"
            else min(amounts)
        )
        if amount < threshold:
            return f"Το απαιτούμενο ποσό είναι {threshold} €."
    if review.get("since") and any(
        not p.get("completed_on")
        or date.fromisoformat(p["completed_on"]) < date.fromisoformat(review["since"])
        for p in proofs
    ):
        return "Ελέγξτε την ημερομηνία παραλαβής του έργου."
    if (
        review.get("hours")
        and sum(p.get("available_hours") or 0 for p in proofs) < review["hours"]
    ):
        return "Ανεπαρκείς διαθέσιμες ώρες."
    return None


def proof_ids(review):
    return list(
        dict.fromkeys([review.get("proof"), *review.get("additional_proofs", [])])
    )


def evidence_suggestions(term, capabilities):
    rule = infer_rule(term)
    return {
        **rule,
        "candidates": [
            p["seq"]
            for p in capabilities
            if p["valid"]
            and p["category"] in rule["categories"]
            and all(
                re.search(
                    r"ISO(?:/IEC)?\s*" + n + r"\b",
                    normalized(p["title"] + " " + p["value"]),
                )
                for n in rule["standards"]
            )
        ],
    }
