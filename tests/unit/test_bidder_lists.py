"""Bidder lists in award decisions: where offers are listed, who the
companies are, and what must not be read as a bidder.

The wording follows real ΚΗΜΔΗΣ award decisions of 2026."""

from __future__ import annotations

import uuid

import pytest

from services.competitors.bidder_lists import (
    BIDDER,
    WINNER,
    Company,
    CompanyIndex,
    list_key,
    name_keys,
    similar_names,
    tender_bidders,
)
from services.documents.bidders import LIST, SENTENCE, TABLE, extract_bidders, plain_text


def names(text: str, basis: str | None = None) -> list[str]:
    return [m.name for m in extract_bidders([(1, text)]) if basis is None or m.basis == basis]


def company(name: str, afm: str) -> Company:
    return Company(uuid.uuid4(), afm, name)


def test_plain_text_keeps_positions_and_unifies_look_alikes():
    text = "Ανώνυμη ΕTΑΙΡΕΙΑ ΐ ß"
    assert len(plain_text(text)) == len(text)
    assert plain_text("AEBE") == plain_text("ΑΕΒΕ")


def test_numbered_list_after_offers_were_submitted():
    text = (
        "Ανταποκρίθηκαν (υπέβαλαν προσφορά) οι:\n"
        "1. ΓΙΟΥΚΑ ΑΕ, ΒΙΟΜ/ΝΙΑ ΠΛΑΣΤΙΚΩΝ ΕΔΡΑ: ΣΙΝΔΟΣ ΑΦΜ:997993920, ΔΟΥ: ΦΑΕ\n"
        "2. ΕΥΡΟΜΑΡΤ ΑΝΩΝΥΜΗ ΕΤΑΙΡΕΙΑ ΕΔΡΑ: ΓΕΡΑΚΑΣ ΑΦΜ.094284004\n"
        "3. BBD ΝΙΚ.ΛΑΪΝΙΩΤΗΣ ΑΕΒΕ ΕΔΡΑ: ΔΡΕΠΑΝΟ\n\nΗ Επιτροπή αποσφράγισε τους φακέλους."
    )
    found = extract_bidders([(4, text)])
    assert [m.name for m in found] == ["ΓΙΟΥΚΑ ΑΕ", "ΕΥΡΟΜΑΡΤ ΑΝΩΝΥΜΗ ΕΤΑΙΡΕΙΑ", "BBD ΝΙΚ.ΛΑΪΝΙΩΤΗΣ ΑΕΒΕ"]
    assert {m.basis for m in found} == {LIST} and {m.page for m in found} == {4}
    assert len({m.group for m in found}) == 1


def test_esidis_table_with_and_without_row_numbers():
    numbered = (
        "α/α Οικονομικός φορέας Αριθμός προσφοράς\n1 ELMON ΑΝΩΝΥΜΗ ΕΜΠΟΡΙΚΗ ΕΤΑΙΡΕΙΑ 502011\n"
        "2 ΗΛΙΑΣ ΓΕΩΡΓΙΟΠΟΥΛΟΣ ΣΙΑ ΟΕ 501288\n\n4. Σύμφωνα με το άρθρο 2.4.2.5"
    )
    assert names(numbered, TABLE) == ["ELMON ΑΝΩΝΥΜΗ ΕΜΠΟΡΙΚΗ ΕΤΑΙΡΕΙΑ", "ΗΛΙΑΣ ΓΕΩΡΓΙΟΠΟΥΛΟΣ ΣΙΑ ΟΕ"]
    plain = "Οικονομικός Φορέας Α/Α Υποβολής\nGKS KERNEL ΥΠΗΡΕΣΙΩΝ \nΑΣΦΑΛΕΙΑΣ ΜΟΝΟΠΡΟΣΩΠΗ ΙΚΕ 516347\nΑΛΦΑ GUARD ΑΕ 516400\n"
    assert names(plain, TABLE) == ["GKS KERNEL ΥΠΗΡΕΣΙΩΝ ΑΣΦΑΛΕΙΑΣ ΜΟΝΟΠΡΟΣΩΠΗ ΙΚΕ", "ΑΛΦΑ GUARD ΑΕ"]


def test_a_stated_number_of_offers_vouches_for_names_without_a_legal_form():
    text = "Στο διαγωνισμό κατατέθηκαν 3 προσφορές ήτοι:\no MEDI-SUP A.E.\no HOSPITAL LINE\no EUROMEDICAL Μ.Ε.Π.Ε.\n9. Την απόφαση"
    assert names(text, LIST) == ["MEDI-SUP A.E", "HOSPITAL LINE", "EUROMEDICAL Μ.Ε.Π.Ε"]
    # the count does not match: "HOSPITAL LINE" alone proves nothing
    assert names(text.replace("κατατέθηκαν 3", "κατατέθηκαν 4"), LIST) == []


@pytest.mark.parametrize("text", [
    "Στη συνεδρίαση συμμετείχαν:\n1. Φάνης Σπανός, με φυσική παρουσία\n2. Αριστείδης Τασιός, μέσω zoom\n",
    "Με την πρόσκληση προσκλήθηκαν δύο οικονομικοί φορείς να υποβάλουν προσφορά:\n1. ΑΛΦΑ ΑΕ\n2. ΒΗΤΑ ΑΕ\n",
    "δύο οικονομικοί φορείς: 1) ΑΜΑΝΤΑ Α.Ε. και 2) ΤΡΟΦΟΕΜΠΟΡΙΚΗ ΕΠΕ, αλλά προσφορά κατατέθηκε μόνο από τον πρώτο",
    "Με την προσφορά υποβλήθηκαν τα εξής:\n1. Ασφαλιστική ενημερότητα\n2. Φορολογική ενημερότητα\n3. Εγγυητική επιστολή\n",
    "Οι οικονομικοί φορείς υποχρεούνται να υποβάλλουν ηλεκτρονικά τιμολόγια\n1. Απλό αρχείο εικόνας\n2. Σκαναρισμένο τιμολόγιο\n",
])
def test_members_invitations_and_documents_are_not_bidders(text):
    winners = {"094284004": company("ΑΛΦΑ ΑΕ", "094284004")}
    mentions = extract_bidders([(1, text)])
    assert [b for b in tender_bidders(mentions, winners=winners, index=CompanyIndex([])) if b.role == BIDDER] == []


def test_rejected_offer_in_a_sentence():
    text = (
        "την απόρριψη της προσφοράς του οικονομικού φορέα «SMART N S ΤΕΧΝΟΛΟΓΙΚΗ ΑΝΩΝΥΜΗ ΕΤΑΙΡΕΙΑ» και την αποδοχή "
        "της προσφοράς του οικονομικού φορέα «SPACE HELLAS ΑΝΩΝΥΜΗ ΕΤΑΙΡΕΙΑ»."
    )
    found = {m.name.split()[0]: m for m in extract_bidders([(4, text)])}
    assert found["SMART"].rejected and not found["SPACE"].rejected and found["SMART"].basis == SENTENCE


def test_names_match_across_legal_forms_scripts_and_abbreviations():
    assert name_keys("ECOBIOCHEM E.E.") == name_keys("ECOBIOCHEM Ε.Ε")  # Latin and Greek letters
    assert set(name_keys("ΜΟΒΙΑΚ Α.Ε.")) & set(name_keys("ΜΟΒΙΑΚ ΑΝΩΝΥΜΗ ΕΤΑΙΡΕΙΑ"))
    assert similar_names("ΑΝ. ΜΑΥΡΟΓΕΝΗΣ ΑΕ", "ΑΝΑΣΤΑΣΙΟΣ ΜΑΥΡΟΓΕΝΗΣ ΙΑΤΡΟΤΕΧΝΟΛΟΓΙΚΑ ΕΙΔΗ ΑΕ")
    assert similar_names("ΜΕΝΤΙΠΛΑΤ ΕΠΕ", "MEDIPLAT ΕΠΕ")
    assert not similar_names("ΠΛΕΓΜΑ ΙΑΤΡΙΚΑ ΑΕ", "ΒΙΣΤΑ ΙΑΤΡΙΚΑ Α.Ε")


def test_index_drops_shared_names_and_names_typed_next_to_the_wrong_afm():
    dei, alfa, twin_a, twin_b = (company(n, a) for n, a in (
        ("ΔΗΜΟΣΙΑ ΕΠΙΧΕΙΡΗΣΗ ΗΛΕΚΤΡΙΣΜΟΥ ΑΕ", "090000045"), ("ΑΛΦΑ ΚΑΘΑΡΙΣΜΟΙ ΙΚΕ", "999999999"),
        ("ΔΙΔΥΜΟΣ ΑΕ", "111111111"), ("ΔΙΔΥΜΟΣ ΕΠΕ", "222222222")))
    index = CompanyIndex([
        (dei, [], []), (alfa, [], ["ΔΗΜΟΣΙΑ ΕΠΙΧΕΙΡΗΣΗ ΗΛΕΚΤΡΙΣΜΟΥ"]), (twin_a, [], []), (twin_b, [], []),
    ])
    assert index.find("Δημόσια Επιχείρηση Ηλεκτρισμού Α.Ε.", None) == (dei, "NAME")
    assert index.find("ΔΙΔΥΜΟΣ", None) == (None, None)
    assert index.find("οτιδήποτε", "222222222") == (twin_b, "AFM")


LIST_TEXT = (
    "Υποβλήθηκαν οι κάτωθι προσφορές:\n1. ΚΡΟΝΟΣ Α.Ε. 7827/02-06-26\n2. ΚΑΝΕΛΛΑΚΗΣ Α.Ε. 7828/02-06-26\n"
    "3. ΣΙΑΡΑΜΠΗΣ Ι.Κ.Ε. 7829/02-06-26\n\n"
)


def test_a_list_counts_only_when_the_official_winner_is_in_it():
    kronos, kanellakis = company("ΚΡΟΝΟΣ Α.Τ.Ε", "094000001"), company("ΚΑΝΕΛΛΑΚΗΣ Α.Ε.", "094000002")
    index = CompanyIndex([(kronos, [], []), (kanellakis, [], [])])
    mentions = extract_bidders([(2, LIST_TEXT)])
    bidders = tender_bidders(mentions, winners={kronos.afm: kronos}, index=index)
    assert [(b.role, b.company) for b in bidders] == [(WINNER, kronos), (BIDDER, kanellakis), (BIDDER, None)]
    # quoted from another tender, or a decision that approves unrelated purchases
    other = company("ΑΣΧΕΤΗ ΑΕ", "094000009")
    assert tender_bidders(mentions, winners={other.afm: other}, index=index) == []
    assert tender_bidders(mentions, winners={}, index=index) == []


def test_list_key_is_the_same_for_the_lots_of_one_tender_only():
    first = extract_bidders([(2, "26AWRD019598837 2026-08-07\n" + LIST_TEXT)])
    second = extract_bidders([(2, "26AWRD019598911 2026-08-09\n" + LIST_TEXT + "Κατακυρώνει το τμήμα 2.")])
    next_year = extract_bidders([(2, LIST_TEXT.replace("02-06-26", "03-06-27"))])
    assert list_key(first) == list_key(second) != list_key(next_year)
    assert list_key(extract_bidders([(1, "απόρριψη της προσφοράς της εταιρείας «ΑΛΦΑ ΑΕ»")])) is None


def test_a_decision_that_also_awards_to_another_bidder_is_noticed():
    """ΚΗΜΔΗΣ recorded one winner; the decision shares the items among several."""
    kronos, kanellakis = company("ΚΡΟΝΟΣ Α.Τ.Ε", "094000001"), company("ΚΑΝΕΛΛΑΚΗΣ Α.Ε.", "094000002")
    index = CompanyIndex([(kronos, [], []), (kanellakis, [], [])])

    def flags(decision: str) -> dict[str, bool]:
        found = tender_bidders(extract_bidders([(2, LIST_TEXT + decision)]), winners={kronos.afm: kronos}, index=index)
        return {b.name.split()[0]: b.awarded_in_text for b in found if b.role == BIDDER}

    assert flags("Για τα είδη 1-4: Κατακυρώνονται στην εταιρία ΚΡΟΝΟΣ Α.Ε. Για τα είδη 5-10: Κατακυρώνονται στην "
                 "εταιρία ΚΑΝΕΛΛΑΚΗΣ Α.Ε.") == {"ΚΑΝΕΛΛΑΚΗΣ": True, "ΣΙΑΡΑΜΠΗΣ": False}
    assert flags("Απορρίπτεται η προσφορά της εταιρείας ΚΑΝΕΛΛΑΚΗΣ Α.Ε. και αναδεικνύεται μειοδότης η ΚΡΟΝΟΣ Α.Ε. "
                 "με κριτήριο κατακύρωσης την τιμή.") == {"ΚΑΝΕΛΛΑΚΗΣ": False, "ΣΙΑΡΑΜΠΗΣ": False}


def test_a_mistyped_afm_does_not_hide_the_real_company():
    real = Company(uuid.uuid4(), "093628458", "BBD ΝΙΚ.ΛΑΪΝΙΩΤΗΣ ΑΕΒΕ", acts=393, registered=True)
    slip = Company(uuid.uuid4(), "001897297", "BBD ΝΙΚ ΛΑΪΝΙΩΤΗΣ", acts=1)
    assert CompanyIndex([(slip, [], []), (real, [], [])]).find("BBD ΝΙΚ. ΛΑΪΝΙΩΤΗΣ Α.Ε.Β.Ε.", None) == (real, "NAME")
    # two real companies of the same name, or no registry record to tell them apart: no guess
    rival = Company(uuid.uuid4(), "094000001", "BBD ΝΙΚ ΛΑΪΝΙΩΤΗΣ", acts=2, registered=True)
    assert CompanyIndex([(rival, [], []), (real, [], [])]).find("BBD ΝΙΚ. ΛΑΪΝΙΩΤΗΣ", None) == (None, None)
    close = Company(uuid.uuid4(), "094000002", "BBD ΝΙΚ ΛΑΪΝΙΩΤΗΣ", acts=60)
    assert CompanyIndex([(close, [], []), (real, [], [])]).find("BBD ΝΙΚ. ΛΑΪΝΙΩΤΗΣ", None) == (None, None)
