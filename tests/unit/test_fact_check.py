"""The company facts register decides a term only when every reading of it
gives the same answer, and always cites the confirmed fact it used."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from services.product.fact_check import Context, check_term, numbers_on_page, to_decimal
from services.product.qualification import matrix, term_key

DEADLINE = date(2027, 1, 15)  # the last closed year is 2026
DOC = str(uuid4())


def fact(seq, category, title, value="", *, amount=None, year=None, valid_from="2020-01-01", expires=None,
         valid=True):
    return dict(seq=seq, category=category, title=title, value=value,
                amount_eur=None if amount is None else str(amount), period_year=year,
                valid_from=valid_from, expires=expires, valid=valid, register=True, partner_id=None)


REGISTRY = fact(1, "REGISTRATION", "Εγγραφή στο ΓΕΜΗ", "Κατάσταση: Ενεργή (ACTIVE) · αριθμός ΓΕΜΗ 1 · ΙΚΕ",
                valid_from="2013-06-05")
TURNOVER = [fact(10 + year - 2018, "TURNOVER", f"Κύκλος εργασιών {year}", amount=amount, year=year,
                 valid_from=f"{year}-12-31")
            for year, amount in zip(range(2018, 2027), (300_000, 320_000, 340_000, 360_000, 400_000, 450_000,
                                                         500_000, 520_000, 540_000))]
ISO_9001 = fact(30, "CERTIFICATE", "ISO 9001:2015", "TÜV", expires="2028-06-30")
ISO_27001_OLD = fact(31, "CERTIFICATE", "ISO/IEC 27001:2013", "TÜV", expires="2028-06-30")
ISO_14001_LAPSING = fact(32, "CERTIFICATE", "ISO 14001:2015", "TÜV", expires="2026-12-31", valid=False)
GUARANTEE = fact(40, "GUARANTEE", "Όριο εγγυητικών επιστολών", "Τράπεζα", amount=150_000)


def context(*facts, pages=None):
    return Context(facts=list(facts), horizon=DEADLINE, page_numbers=pages or {})


def term(kind, text, *, requirement_type=None, threshold=None, source="AI_READING", page=2, **extra):
    return dict(kind=kind, title=text[:60], description=text, threshold=threshold, source=source,
                requirement_type=requirement_type or {"TURNOVER": "FINANCIAL", "GUARANTEE": "FINANCIAL",
                                                      "CERTIFICATE": "CERTIFICATE"}.get(kind, "ELIGIBILITY"),
                evidence_document_id=DOC, evidence_page=page, source_excerpt=text, mandatory=True,
                status="UNREVIEWED", **extra)


def on_page(*amounts):
    return {(DOC, 2): numbers_on_page(" ".join(amounts))}


# --- amounts -----------------------------------------------------------------

def test_amounts_in_greek_and_english_formats():
    assert to_decimal("400.000,00") == to_decimal("400,000.00") == to_decimal("400000") == Decimal(400000)
    assert to_decimal("2.000.000") == Decimal(2_000_000)
    assert to_decimal("1.2.3,4.5") is None
    assert Decimal(200000) in numbers_on_page("τουλάχιστον διακοσίων χιλιάδων ευρώ (200.000,00 €)")


# --- registration ---------------------------------------------------------------

def test_active_registration_is_met_and_cites_the_fact():
    found = check_term(term("REGISTRATION", "Εγγραφή στο οικείο Επιμελητήριο ή στο ΓΕΜΗ."), context(REGISTRY))
    assert (found.status, found.facts) == ("MET", (1,))
    assert "05/06/2013" in found.reason


@pytest.mark.parametrize("status", ["INACTIVE", "Ανενεργή", "DEREGISTERED", "σε εκκαθάριση"])
def test_a_registration_not_in_force_does_not_count(status):
    inactive = dict(REGISTRY, value=f"Κατάσταση: {status}")
    found = check_term(term("REGISTRATION", "Εγγραφή στο ΓΕΜΗ."), context(inactive))
    assert found.status == "UNREVIEWED"


def test_a_special_register_stays_for_the_owner_unless_offered_as_an_alternative():
    special = check_term(term("REGISTRATION", "Εγγραφή στο ΜΗΤΕ και στο Επιμελητήριο."), context(REGISTRY))
    assert special.status == "UNREVIEWED" and "ειδικό μητρώο" in special.reason
    alternative = check_term(
        term("REGISTRATION", "Εγγραφή στο Επιμελητήριο ή στο Μητρώο Κατασκευαστών Αμυντικού Υλικού."),
        context(REGISTRY))
    assert alternative.status == "MET"
    related = check_term(term("REGISTRATION", "Εγγραφή στο ΓΕΜΗ με δραστηριότητα συναφή με το αντικείμενο."),
                         context(REGISTRY))
    assert related.status == "UNREVIEWED" and "ΚΑΔ" in related.reason


def test_registration_without_a_confirmed_fact_says_what_to_add():
    found = check_term(term("REGISTRATION", "Εγγραφή στο ΓΕΜΗ."), context())
    assert found.status == "UNREVIEWED" and not found.facts


# --- turnover -------------------------------------------------------------------

TURNOVER_TERM = ("Μέσος γενικός ετήσιος κύκλος εργασιών των τριών (3) τελευταίων διαχειριστικών χρήσεων "
                 "τουλάχιστον {} €.")


def test_turnover_above_the_threshold_every_year_is_met():
    text = TURNOVER_TERM.format("200.000,00")
    found = check_term(term("TURNOVER", text), context(*TURNOVER, pages=on_page("200.000,00 €")))
    assert found.status == "MET"
    # Every year a reading could mean, 2023–2026, is cited.
    assert found.facts == (15, 16, 17, 18)


def test_an_amount_the_model_wrote_must_be_on_the_cited_page():
    found = check_term(term("TURNOVER", TURNOVER_TERM.format("200.000")), context(*TURNOVER))
    assert found.status == "UNREVIEWED" and "σελίδα" in found.reason
    # A term entered by hand needs no page.
    manual = check_term(term("TURNOVER", TURNOVER_TERM.format("200.000"), source=None), context(*TURNOVER))
    assert manual.status == "MET"


def test_turnover_below_the_threshold_every_year_needs_a_partner():
    text = TURNOVER_TERM.format("5.000.000")
    found = check_term(term("TURNOVER", text), context(*TURNOVER, pages=on_page("5.000.000")))
    assert found.status == "MISSING" and "ένωση" in found.action
    # On an eligibility term a gap is never final: it stays a gap to look at.
    eligibility = check_term(term("TURNOVER", text, requirement_type="ELIGIBILITY"),
                             context(*TURNOVER, pages=on_page("5.000.000")))
    assert eligibility.status == "PARTIAL"


def test_turnover_without_a_per_year_wording_may_be_a_total():
    # 4 x ~500.000: no year reaches 1.000.000, but the total does.
    text = "Κύκλος εργασιών των τριών τελευταίων χρήσεων τουλάχιστον 1.000.000 €."
    found = check_term(term("TURNOVER", text), context(*TURNOVER, pages=on_page("1.000.000")))
    assert found.status == "UNREVIEWED"
    below = check_term(term("TURNOVER", "Συνολικός κύκλος εργασιών τριετίας τουλάχιστον 9.000.000 €."),
                       context(*TURNOVER, pages=on_page("9.000.000")))
    assert below.status == "MISSING" and "συνολικά" in below.reason


def test_turnover_with_a_missing_year_or_a_share_of_the_value_stays_open():
    missing = check_term(term("TURNOVER", TURNOVER_TERM.format("200.000")),
                         context(*TURNOVER[:-1], pages=on_page("200.000")))
    assert missing.status == "UNREVIEWED" and "2026" in missing.reason
    relative = check_term(term("TURNOVER", "Κύκλος εργασιών ίσος με το 100% της εκτιμώμενης αξίας της σύμβασης."),
                          context(*TURNOVER))
    assert relative.status == "UNREVIEWED"
    specific = check_term(term("TURNOVER", "Ειδικός ετήσιος κύκλος εργασιών στο αντικείμενο 200.000 €."),
                          context(*TURNOVER, pages=on_page("200.000")))
    assert specific.status == "UNREVIEWED" and "ειδικός" in specific.reason


def test_stated_years_set_the_window():
    text = "Ετήσιος κύκλος εργασιών για τις χρήσεις 2023, 2024 και 2025 τουλάχιστον 200.000 €."
    found = check_term(term("TURNOVER", text), context(*TURNOVER[:-1], pages=on_page("200.000")))
    assert found.status == "MET" and found.facts == (15, 16, 17)


# --- certificates -----------------------------------------------------------------

def test_a_valid_certificate_is_met():
    found = check_term(term("CERTIFICATE", "Πιστοποίηση ISO 9001:2015 σε ισχύ."), context(ISO_9001))
    assert (found.status, found.facts) == ("MET", (30,))


def test_an_older_version_than_asked_does_not_count():
    found = check_term(term("CERTIFICATE", "Πιστοποίηση ISO/IEC 27001:2022."), context(ISO_27001_OLD))
    assert found.status == "UNREVIEWED" and "27001:2022" in found.reason


def test_a_certificate_lapsing_before_the_deadline_asks_for_renewal_not_a_partner():
    found = check_term(term("CERTIFICATE", "Πιστοποίηση ISO 14001."), context(ISO_14001_LAPSING))
    assert found.status == "UNREVIEWED"
    assert found.facts == (32,) and "Ανανεώστε" in found.action


def test_certificates_of_others_or_of_a_scope_stay_for_the_owner():
    maker = check_term(term("CERTIFICATE", "Ο κατασκευαστής του προσφερόμενου εξοπλισμού διαθέτει ISO 9001."),
                       context(ISO_9001))
    assert maker.status == "UNREVIEWED"
    scope = check_term(term("CERTIFICATE", "ISO 9001 με πεδίο εφαρμογής την ανάπτυξη λογισμικού."),
                       context(ISO_9001))
    assert scope.status == "UNREVIEWED" and scope.facts == (30,)
    two = check_term(term("CERTIFICATE", "ISO 9001 και ISO 22301."), context(ISO_9001))
    assert two.status == "UNREVIEWED" and "22301" in two.reason


# --- guarantees and insurance --------------------------------------------------------

def test_a_guarantee_limit_against_a_stated_amount():
    text = "Εγγυητική επιστολή καλής εκτέλεσης ύψους 100.000 €."
    met = check_term(term("GUARANTEE", text), context(GUARANTEE, pages=on_page("100.000")))
    assert (met.status, met.facts) == ("MET", (40,))
    short = check_term(term("GUARANTEE", text.replace("100.000", "200.000")),
                       context(GUARANTEE, pages=on_page("200.000")))
    assert short.status == "UNREVIEWED" and "Αυξήστε" in short.action
    share = check_term(term("GUARANTEE", "Εγγύηση συμμετοχής 2% της εκτιμώμενης αξίας."), context(GUARANTEE))
    assert share.status == "UNREVIEWED"
    none = check_term(term("INSURANCE", "Ασφάλιση αστικής ευθύνης 500.000 €."), context(pages=on_page("500.000")))
    assert none.status == "UNREVIEWED" and "ασφαλιστική" in none.reason


def test_terms_that_need_judgement_are_not_checked():
    assert check_term(term("EXPERIENCE", "Δύο (2) συναφή έργα την τελευταία τριετία."), context(*TURNOVER)) is None
    assert check_term(term("STAFF", "Υπεύθυνος έργου με 10 έτη εμπειρίας."), context()) is None


# --- the matrix ---------------------------------------------------------------------

def test_the_register_settles_unreviewed_terms_and_a_review_overrides_it():
    terms = [
        dict(term("REGISTRATION", "Εγγραφή στο ΓΕΜΗ."), id="ai-0"),
        dict(term("CERTIFICATE", "ISO 22301."), id="ai-1"),
        dict(term("EXPERIENCE", "Δύο έργα."), id="ai-2"),
        dict(term("CERTIFICATE", "ISO 9001."), id="manual", source=None, status="MISSING"),
    ]
    rows = matrix(terms, [], [REGISTRY, ISO_9001], context(REGISTRY, ISO_9001))
    registration, missing_iso, experience, manual = rows
    assert (registration["status"], registration["proof"], registration["proof_ids"]) == ("MET", 1, [1])
    assert registration["fact_check"]["facts"] == [1]
    assert missing_iso["status"] == "UNREVIEWED" and "22301" in missing_iso["fact_check"]["reason"]
    assert experience["status"] == "UNREVIEWED" and "fact_check" not in experience
    # A status the workspace set by hand is kept.
    assert manual["status"] == "MISSING" and "fact_check" not in manual

    review = dict(kind="REVIEW", seq=99, actor_id=None, payload=dict(
        term=term_key(terms[0]), status="MISSING", rationale="Η εγγραφή έληξε", source="desk"))
    reviewed = matrix(terms, [review], [REGISTRY], context(REGISTRY))[0]
    assert reviewed["status"] == "MISSING" and "fact_check" not in reviewed
    # Without a register the old behaviour holds.
    assert matrix(terms, [], [], None)[0]["status"] == "UNREVIEWED"


def test_a_model_met_is_only_a_suggestion_until_the_register_or_a_review_confirms_it():
    read = dict(term("STAFF", "Ομάδα έργου."), status="MET")
    row = matrix([read], [], [], context())[0]
    assert (row["status"], row["suggested"]) == ("UNREVIEWED", "MET")


# --- the reading panel shows the verdict's status -------------------------------------

def test_reading_terms_carry_the_verdict_status():
    from apps.api.routers.requirement_readings import term_checks

    result = {"requirements": [
        {"kind": "REGISTRATION", "requirement": "Εγγραφή στο ΓΕΜΗ.", "threshold": None, "document_id": DOC,
         "page_number": 2, "quote": "ΓΕΜΗ", "quote_found": "EXACT", "company_status": "MET"},
        {"kind": "STAFF", "requirement": "Ομάδα έργου.", "threshold": None, "document_id": DOC, "page_number": 3,
         "quote": "Ομάδα", "quote_found": "EXACT", "company_status": "UNKNOWN"},
        {"kind": "OTHER", "requirement": "Χωρίς αντιστοίχιση.", "threshold": None, "document_id": DOC,
         "page_number": 4, "quote": "x", "quote_found": "EXACT", "company_status": "UNKNOWN"},
    ]}
    terms = [
        dict(id="ai-0", title="Εγγραφή στο ΓΕΜΗ.", evidence_document_id=DOC, evidence_page=2, status="MET",
             proof_ids=[1], fact_check={"status": "MET", "reason": "Ενεργή", "facts": [1], "action": None}),
        # Entered by hand on the bid with the same title and page: it stands for the read term.
        dict(id=str(uuid4()), title="Ομάδα έργου.", evidence_document_id=DOC, evidence_page=3, status="MET",
             review=7, review_reason="Υπάρχει ομάδα", proof_ids=[5]),
    ]
    registration, staff, unmatched = term_checks(result, terms)
    assert (registration.status, registration.by, registration.facts) == ("MET", "FACTS", [1])
    assert (staff.status, staff.by, staff.reason) == ("MET", "REVIEW", "Υπάρχει ομάδα")
    assert unmatched is None


# --- suggestions from public records ----------------------------------------------------

def test_suggestions_are_shaped_for_the_checks():
    from services.product.company_facts import certificate_fact, contract_fact, registry_fact, turnover_fact

    registry = registry_fact(dict(id=uuid4(), legal_form="ΙΚΕ", company_status="ACTIVE", gemi_number="123",
                                  gemi_registration_date=date(2013, 6, 5),
                                  observed_at=datetime(2026, 1, 1, tzinfo=timezone.utc)))
    found = check_term(term("REGISTRATION", "Εγγραφή στο ΓΕΜΗ."),
                       context(dict(registry, seq=1, valid=True, valid_from=registry["valid_from"].isoformat())))
    assert found.status == "MET"
    struck = registry_fact(dict(id=uuid4(), legal_form=None, company_status="DEREGISTERED", gemi_number=None,
                                gemi_registration_date=None, observed_at=datetime(2026, 1, 1, tzinfo=timezone.utc)))
    assert struck["valid_from"] == date(2026, 1, 1) and "DEREGISTERED" in struck["value"]

    entity = uuid4()
    turnover = turnover_fact(dict(entity_id=entity, fiscal_year=2025, statement_year=2025,
                                  turnover=Decimal("812345.67"), document_url="javascript:alert(1)"))
    assert (turnover["valid_from"], turnover["period_year"], turnover["source_url"]) == (date(2025, 12, 31), 2025, None)
    assert turnover["source_ref"].endswith(":2025:2025:812345.67")

    issued_after = certificate_fact(dict(id=uuid4(), title="ISO 9001", certificate_type="ISO", issuer=None,
                                         reference_number="A1", issued_at=date(2025, 5, 1),
                                         expires_at=date(2025, 1, 1), created_at=datetime.now(timezone.utc),
                                         updated_at=datetime(2025, 5, 1, tzinfo=timezone.utc)))
    assert issued_after["valid_from"] == issued_after["expires"] == date(2025, 1, 1)

    contract = contract_fact(dict(process_id=uuid4(), act_type="AWARD", signed_on=date(2026, 3, 2), title=" Έργο  Α ",
                                  amount=Decimal("1000"), gross=True, buyer_name="ΔΗΜΟΣ Α"))
    assert contract["title"] == "Έργο Α" and "με ΦΠΑ" in contract["value"] and contract["category"] == "REFERENCE"


def test_a_fact_entered_by_hand_is_complete():
    from services.product.company_facts import NewFact

    base = dict(category="TURNOVER", title="Κύκλος εργασιών 2025", value="Ισολογισμός", valid_from="2025-12-31")
    with pytest.raises(ValidationError):
        NewFact(**base, amount_eur="100000")  # no year
    with pytest.raises(ValidationError):
        NewFact(**base, period_year=2025)  # no amount
    with pytest.raises(ValidationError):
        NewFact(**dict(base, category="CERTIFICATE"), source_url="ftp://x")
    with pytest.raises(ValidationError):
        NewFact(**dict(base, category="CERTIFICATE"), expires="2025-01-01")
    assert NewFact(**base, amount_eur="100000", period_year=2025).amount_eur == Decimal(100000)
