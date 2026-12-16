"""HTML extraction, website facts, page choice and site verification."""

from __future__ import annotations

import uuid

from services.web_intel import facts as F
from services.web_intel.html_extract import Page, parse_html
from services.web_intel.website import (
    GEMI_EMAIL_DOMAIN,
    GEMI_WEBSITE,
    choose_pages,
    merge_facts,
    page_kind,
    website_candidates,
)

HOME = """
<html><head><title>Δομική Κρήτης ΑΕ</title><meta name="description" content="Τεχνική εταιρεία">
<script>var x = "ISO 9999";</script><style>.a{}</style></head>
<body>
<nav>
  <a href="/el/%CE%B5%CF%84%CE%B1%CE%B9%CF%81%CE%B5%CE%AF%CE%B1">Η εταιρεία</a>
  <a href="/erga/">Έργα</a>
  <a href="/services">Υπηρεσίες</a>
  <a href="/pistopoiiseis">Πιστοποιήσεις</a>
  <a href="/contact">Επικοινωνία</a>
  <a href="/files/brochure.pdf">Φυλλάδιο</a>
  <a href="https://other.gr/erga">Άλλο site</a>
  <a href="mailto:info@domiki.gr">email</a>
  <a href="https://www.facebook.com/domikikritis/">fb</a>
  <a href="https://www.facebook.com/sharer/sharer.php?u=x">share</a>
  <a href="https://www.linkedin.com/in/some-person/">person</a>
  <a href="https://www.linkedin.com/company/domiki-kritis/">li</a>
</nav>
<article><h1>Κατασκευές δημοσίων έργων</h1>
<p>Πιστοποιημένοι κατά ISO 9001:2015 και ISO-14001, μέλος ΜΕΕΠ 4ης τάξης.</p>
<p>Ολοκληρώσαμε έργα για τον Δήμο Ηρακλείου και την Περιφέρεια Κρήτης.</p>
</article>
<footer>Λεωφ. Κνωσού 10, Τ.Κ. 713 05 Ηράκλειο · Τηλ. 2810 123456 · ΑΦΜ 099 123 456</footer>
</body></html>
"""


def test_parse_html_keeps_text_links_headings_and_drops_scripts():
    page = parse_html(HOME, "https://www.domiki.gr/")
    assert page.title == "Δομική Κρήτης ΑΕ"
    assert page.description == "Τεχνική εταιρεία"
    assert "ISO 9999" not in page.text
    assert page.headings == ["Κατασκευές δημοσίων έργων"]
    assert "Δήμο Ηρακλείου" in page.main_text and "Λεωφ." not in page.main_text
    hrefs = [href for href, _ in page.links]
    assert "https://www.domiki.gr/erga/" in hrefs
    assert not any(href.startswith("mailto:") for href in hrefs)


def test_page_choice_by_kind_same_site_only():
    page = parse_html(HOME, "https://www.domiki.gr/")
    chosen = choose_pages(page, "domiki.gr", limit=7)
    kinds = [kind for _, kind in chosen]
    assert set(kinds) == {"about", "references", "services", "certifications", "contact"}
    assert all("other.gr" not in url and not url.endswith(".pdf") for url, _ in chosen)
    assert page_kind("https://x.gr/el/%CF%85%CF%80%CE%B7%CF%81%CE%B5%CF%83%CE%AF%CE%B5%CF%82", "") == "services"


def test_certifications_offices_references_and_social_profiles():
    page = parse_html(HOME, "https://www.domiki.gr/")
    certs = {fact.value for fact in F.certifications(page)}
    assert {"ISO 9001", "ISO 14001", "ΜΕΕΠ τάξη 4"} <= certs
    offices = F.offices(page, {"71305": "EL431", "11111": "EL303"})
    assert [(o.postal_code, o.nuts_code) for o in offices] == [("71305", "EL431")]
    assert "Κνωσού" in offices[0].evidence_quote
    heraklion, crete = uuid.uuid4(), uuid.uuid4()
    buyers = F.BuyerIndex([(heraklion, "ΔΗΜΟΣ ΗΡΑΚΛΕΙΟΥ"), (crete, "ΠΕΡΙΦΕΡΕΙΑ ΚΡΗΤΗΣ"),
                           (uuid.uuid4(), "ΔΗΜΟΣ ΧΑΝΙΩΝ")])
    refs = {fact.related_entity_id for fact in F.references(page, buyers)}
    assert refs == {heraklion, crete}
    profiles = {fact.normalized_value for fact in F.social_profiles(page)}
    assert profiles == {"facebook.com/domikikritis", "linkedin.com/company/domiki-kritis"}


def test_buyer_index_unique_prefix_only():
    a, b = uuid.uuid4(), uuid.uuid4()
    index = F.BuyerIndex([(a, "ΓΕΝΙΚΟ ΝΟΣΟΚΟΜΕΙΟ ΗΡΑΚΛΕΙΟΥ ΒΕΝΙΖΕΛΕΙΟ"), (b, "ΔΗΜΟΣ ΚΩ"),
                          (uuid.uuid4(), "ΔΗΜΟΣ ΚΩΣ ΝΟΤΙΟΣ"), (uuid.uuid4(), "ΔΗΜΟΣ ΚΩΣ ΒΟΡΕΙΟΣ")])
    assert index.resolve("ΓΕΝΙΚΟ ΝΟΣΟΚΟΜΕΙΟ ΗΡΑΚΛΕΙΟΥ")[0] == a
    assert index.resolve("ΔΗΜΟΣ ΚΩ")[0] == b
    assert index.resolve("ΔΗΜΟΣ ΚΩΣ") is None  # two buyers start with it


def test_offices_need_an_address_shape_and_a_known_postcode():
    page = Page("u", text="Τηλ. 210 1234567\nΤιμή 123,45 €\nAthens – 11525\nΑρχική\nΓκιώνας 1Α, 144 51 Μεταμόρφωση")
    found = {fact.postal_code for fact in F.offices(page, {"11525": "EL303", "14451": "EL301", "12345": "X"})}
    assert found == {"11525", "14451"}
    assert all("\n" not in fact.evidence_quote for fact in F.offices(page, {"11525": "EL303"}))


def test_services_only_short_offering_headings():
    page = Page("u", headings=["Υπηρεσίες", "Συντήρηση ανελκυστήρων", "Καινοτομούμε στην Υγεία. Προσφέρουμε Φροντίδα.",
                               "Μελέτη και κατασκευή υποσταθμών", "Not sure where to start?", "Επικοινωνία"])
    assert [fact.value for fact in F.services(page)] == ["Συντήρηση ανελκυστήρων", "Μελέτη και κατασκευή υποσταθμών"]


def test_site_verification_prefers_afm_then_registry_then_name():
    page = parse_html(HOME, "https://www.domiki.gr/")
    assert F.verify_site([page], afm="099123456", names=[], registry_declared=False) == F.AFM_ON_SITE
    assert F.verify_site([page], afm="999999999", names=[], registry_declared=True) == F.REGISTRY_DECLARED
    assert F.verify_site([page], afm=None, names=["ΔΟΜΙΚΗ ΚΡΗΤΗΣ Α.Ε."], registry_declared=False) == F.NAME_ON_SITE
    assert F.verify_site([page], afm=None, names=["ΑΛΛΗ ΕΤΑΙΡΕΙΑ Α.Ε."], registry_declared=False) == F.UNVERIFIED


def test_website_candidates_skip_free_mail_and_duplicates():
    assert website_candidates("www.domiki.gr, www.other.gr", "info@domiki.gr") == [("https://www.domiki.gr", GEMI_WEBSITE)]
    assert website_candidates(None, "someone@gmail.com") == []
    assert website_candidates("", "office@cleanattika.gr") == [("https://cleanattika.gr", GEMI_EMAIL_DOMAIN)]


def test_merge_caps_facts_per_type():
    items = [F.WebFact(F.SERVICE, f"s{i}", f"s{i}", "u") for i in range(30)] + [F.WebFact(F.SERVICE, "s1", "s1", "u")]
    assert len(merge_facts(items)) == 15


WIDGETS = """
<html class="av-cookies-no-cookie-consent"><body class="page onetap-root onetap-body-class">
<main><h1>Συμβουλευτικές Υπηρεσίες</h1><h2>Μελέτες ενεργειακής απόδοσης</h2></main>
<div class="onetap-container"><div class="onetap-features-container onetap-feature-color-modules">
  <div class="onetap-features"><h3 class="onetap-box-title"><span class="onetap-title">Color Modules</span></h3></div>
</div><h3>Select your accessibility profile</h3></div>
<div id="cookie-notice"><h2>Ρυθμίσεις cookies</h2><img class="cookie-icon" src="c.png"></div>
<h3><span class="a11y-label">Accessibility Adjustments</span></h3>
<section><h2>Τεχνική υποστήριξη ιατρικών μηχανημάτων</h2></section>
</body></html>
"""


def test_headings_of_accessibility_and_cookie_widgets_are_not_the_company_s():
    page = parse_html(WIDGETS, "https://www.example.gr/services")
    assert page.headings == [
        "Συμβουλευτικές Υπηρεσίες", "Μελέτες ενεργειακής απόδοσης", "Τεχνική υποστήριξη ιατρικών μηχανημάτων",
    ]
    assert "Color Modules" in page.text  # only headings are filtered; the text stays as read
