"""Company aliases, media matching, categories, feeds and ΓΕΜΗ filings."""

from __future__ import annotations

from datetime import date

import pytest

from services.web_intel.filings import BOARD, FINANCIAL_STATEMENTS, parse_filings
from services.web_intel.media import (
    MEDIA_SOURCES,
    MentionMatcher,
    best_search_query,
    categorize,
    parse_feed,
)
from services.web_intel.names import company_aliases, core_name, looks_like_company, unique_aliases
from services.web_intel.text import fold, folded_index


def test_fold_removes_accents_case_and_punctuation():
    assert fold("Δήμος Ηρακλείου") == fold("ΔΗΜΟΣ ΗΡΑΚΛΕΙΟΥ") == "ΔΗΜΟΣ ΗΡΑΚΛΕΙΟΥ"
    assert fold("«Άκτωρ» Α.Τ.Ε.") == "ΑΚΤΩΡ Α Τ Ε"
    folded, offsets = folded_index("Η «Άκτωρ»")
    assert folded == "Η ΑΚΤΩΡ"
    assert offsets[folded.index("ΑΚΤΩΡ")] == 3


def test_core_names_and_sole_traders():
    assert core_name("ΙΝΤΡΑΚΑΤ ΑΝΩΝΥΜΗ ΕΤΑΙΡΕΙΑ ΤΕΧΝΙΚΩΝ ΕΡΓΩΝ") == "ΙΝΤΡΑΚΑΤ ΤΕΧΝΙΚΩΝ ΕΡΓΩΝ"
    assert core_name("ΠΑΠΑΔΟΠΟΥΛΟΣ Α.Ε.") == "ΠΑΠΑΔΟΠΟΥΛΟΣ"
    assert looks_like_company("ΜΕΤΚΑ Α.Ε.")
    assert not looks_like_company("ΓΕΩΡΓΙΟΣ ΠΑΠΑΔΟΠΟΥΛΟΣ")
    assert not looks_like_company("ΓΕΩΡΓΙΟΣ ΠΑΠΑΔΟΠΟΥΛΟΣ ΕΠΕ", legal_form="Ατομική Επιχείρηση")
    assert company_aliases(1, registered_name="ΓΕΩΡΓΙΟΣ ΠΑΠΑΔΟΠΟΥΛΟΣ") == []


def test_aliases_trade_name_first_word_and_uniqueness():
    aliases = company_aliases(1, registered_name="ΑΚΤΩΡ ΑΝΩΝΥΜΗ ΤΕΧΝΙΚΗ ΕΤΑΙΡΕΙΑ", trade_name="ΑΚΤΩΡ Α.Τ.Ε.")
    assert [(a.text, a.kind) for a in aliases] == [("ΑΚΤΩΡ", "TRADE_NAME"), ("ΑΚΤΩΡ ΤΕΧΝΙΚΗ", "REGISTERED_NAME")]
    assert company_aliases(2, registered_name="ΤΕΧΝΙΚΗ ΟΛΥΜΠΙΑΚΗ Α.Ε.") == []  # only common words
    shared = company_aliases(3, registered_name="ΔΟΜΗ Α.Ε.") + company_aliases(4, registered_name="ΔΟΜΗ ΕΠΕ")
    assert unique_aliases(shared) == []
    assert best_search_query(company_aliases(5, registered_name="ΜΕΤΚΑ ΒΙΟΜΗΧΑΝΙΚΗ ΕΜΠΟΡΙΚΗ Α.Ε.")) == "ΜΕΤΚΑ"


@pytest.fixture()
def matcher():
    aliases = []
    for entity, name, trade in [
        ("aktor", "ΑΚΤΩΡ ΑΝΩΝΥΜΗ ΤΕΧΝΙΚΗ ΕΤΑΙΡΕΙΑ", "ΑΚΤΩΡ"),
        ("nearchos", "ΝΕΑΡΧΟΣ ΑΤΕ", None),
        ("anatoli", "ΑΝΑΤΟΛΗ ΜΟΝΟΠΡΟΣΩΠΗ Ι.Κ.Ε.", None),
        ("metka", "ΜΕΤΚΑ ΒΙΟΜΗΧΑΝΙΚΗ ΕΜΠΟΡΙΚΗ Α.Ε.", None),
        ("person", "ΓΕΩΡΓΙΟΣ ΠΑΠΑΔΟΠΟΥΛΟΣ", None),
    ]:
        aliases += company_aliases(entity, registered_name=name, trade_name=trade)
    return MentionMatcher(unique_aliases(aliases))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Ανάδοχος του έργου η «ΑΚΤΩΡ», που υπέγραψε τη σύμβαση", {"aktor": 0.7}),
        ("Η Άκτωρ Α.Τ.Ε. ανέλαβε το έργο", {"aktor": 0.8}),
        ("Στην ΜΕΤΚΑ ΒΙΟΜΗΧΑΝΙΚΗ ΕΜΠΟΡΙΚΗ ανατέθηκε", {"metka": 0.9}),
        ("Δένδιας: Με τις φρεγάτες «Νέαρχος» και «Κίμων» η Ελλάδα", {}),  # quotes, no business words
        ("ΛΙΒΑΝΟΣ ΠΟΛΕΜΟΣ ΣΤΗ ΜΕΣΗ ΑΝΑΤΟΛΗ ΧΕΖΜΠΟΛΑ", {}),  # common word, all-caps tag line
        ("Ο Γεώργιος Παπαδόπουλος δήλωσε", {}),  # people are never matched
        ("Η ακτωρ του χωριού", {}),  # one word, lower case, no marker
    ],
)
def test_matching_rules(matcher, text, expected):
    assert {m.entity_id: m.confidence for m in matcher.find(text)} == expected


def test_mention_snippet_quotes_the_original_text(matcher):
    text = "Πρόλογος. " * 40 + "Ανάδοχος η Άκτωρ ΑΤΕ για το έργο." + " Επίλογος." * 40
    [mention] = matcher.find(text)
    assert mention.matched_name == "Άκτωρ"
    assert "Άκτωρ ΑΤΕ" in mention.snippet and len(mention.snippet) <= 302


def test_categories_are_factual():
    assert categorize("Προσφυγή στην ΑΕΠΠ για τον διαγωνισμό", "") == "DISPUTE"
    assert categorize("Υπεγράφη η σύμβαση για το νέο σχολείο", "") == "AWARD"
    assert categorize("Εγκαίνια του νέου έργου", "") == "PROJECT"
    assert categorize("Αύξηση κερδών", "Ο κύκλος εργασιών αυξήθηκε") == "CORPORATE"
    assert categorize("Καιρός", "Βροχές αύριο") == "OTHER"


RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><title>t</title>
<item><title>\xce\x97 \xc2\xab\xce\x91\xce\x9a\xce\xa4\xce\xa9\xce\xa1\xc2\xbb &amp; co</title>
<link>https://news.gr/a</link><description><![CDATA[<p>Summary <b>text</b></p>]]></description>
<content:encoded><![CDATA[<p>Full body</p>]]></content:encoded><pubDate>Tue, 01 Dec 2026 10:00:00 +0200</pubDate></item>
<item><title>no link</title></item>
<item><title>bad scheme</title><link>javascript:alert(1)</link></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Atom item</title><link rel="alternate" href="https://news.gr/b"/><summary>S</summary>
<updated>2026-11-30T08:00:00Z</updated></entry></feed>"""


def test_parse_rss_and_atom():
    [item] = parse_feed(RSS)
    assert item.title == "Η «ΑΚΤΩΡ» & co" and item.summary == "Summary text"
    assert "Full body" in item.content and item.published_at.isoformat() == "2026-12-01T10:00:00+02:00"
    [entry] = parse_feed(ATOM)
    assert entry.url == "https://news.gr/b" and entry.published_at.year == 2026


def test_parse_feed_rejects_entities_and_non_feeds():
    bomb = b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]><rss><channel><item><title>&b;</title></item></channel></rss>'
    with pytest.raises(Exception):
        parse_feed(bomb)
    with pytest.raises(ValueError):
        parse_feed(b"<html><body>not a feed</body></html>")


def test_media_sources_are_https_and_search_uses_the_feed_host():
    assert all(source.feed_url.startswith("https://") for source in MEDIA_SOURCES)
    kozan = next(source for source in MEDIA_SOURCES if source.domain == "kozan.gr")
    assert kozan.search_url("ΑΒΑΞ").startswith("https://kozan.gr/?s=%CE%91%CE%92%CE%91%CE%9E&feed=rss2")
    assert kozan.region_nuts == "EL53"


def test_filings_classification_and_minimisation():
    body = {"decision": [
        {"kak": "100", "summary": "AE - (Αυτοματοποιημένη Καταχώριση) Ισολογισμός Χρήσης 2019 κ.λπ.",
         "decisionSubject": "Οικονομικές καταστάσεις", "dateAssemblyDecided": "2020-07-01",
         "dateRegistrated": "2020-07-20T00:00:00", "assemblyDecisionUrl": "https://opendata-api.businessportal.gr/x"},
        {"kak": "101", "summary": "Εκλογή νέου ΔΣ: Γεώργιος Παπαδόπουλος πρόεδρος",
         "decisionSubject": "Συγκρότηση σε σώμα Διοικητικού Συμβουλίου", "dateRegistrated": "2021-01-05"},
        {"kak": "100", "summary": "duplicate"},
        {"summary": "no reference and no url"},
    ], "publication": []}
    filings = parse_filings(body)
    assert [f.reference for f in filings] == ["100", "101"]
    financial, board = filings
    assert financial.kind == FINANCIAL_STATEMENTS and financial.fiscal_year == 2019
    assert financial.registered_on == date(2020, 7, 20) and financial.summary.startswith("AE")
    assert board.kind == BOARD and board.summary is None  # names people: subject only


def test_company_named_after_a_person_needs_a_legal_form_in_text():
    aliases = company_aliases("arnaoutis", registered_name="ΠΑΥΛΟΣ ΑΡΝΑΟΥΤΗΣ Α.Ε")
    assert [alias.person_like for alias in aliases] == [True]
    assert best_search_query(aliases) is None  # never searched by a person's name
    matcher = MentionMatcher(aliases)
    assert matcher.find("Ο Παύλος Αρναούτης δήλωσε ότι η σύμβαση") == []
    assert [m.confidence for m in matcher.find("Η Παύλος Αρναούτης Α.Ε. ανέλαβε")] == [0.85]


def test_media_search_moves_down_the_list_past_searched_and_unnamed_companies():
    import uuid

    from services.web_intel.cli import choose_search_targets
    from services.web_intel.names import company_aliases

    a, sole_trader, c, d = (uuid.uuid4() for _ in range(4))
    aliases = []
    for entity_id, name in ((a, "ΑΛΦΑΤΕΚ ΚΑΤΑΣΚΕΥΑΣΤΙΚΗ ΑΕ"), (c, "ΓΑΜΜΑΤΕΚ ΜΗΧΑΝΙΚΗ ΑΕ"), (d, "ΔΕΛΤΑΤΕΚ ΕΝΕΡΓΕΙΑΚΗ ΑΕ")):
        aliases += company_aliases(entity_id, registered_name=name, trade_name=None, legal_form="ΑΕ")
    aliases += company_aliases(sole_trader, registered_name="ΠΑΠΑΔΟΠΟΥΛΟΣ ΙΩΑΝΝΗΣ", trade_name=None, legal_form=None)
    winners = [(a, 10), (sole_trader, 9), (c, 8), (d, 7)]
    recent = {(a, "ertnews.gr")}  # searched at one publisher this month

    targets = choose_search_targets(winners, aliases, recent, limit=2)
    assert [t.entity_id for t in targets] == [c, d]
    assert all(t.query for t in targets)
    # a company asked for by id is searched even if searched recently
    assert [t.entity_id for t in choose_search_targets([(a, 0)], aliases, recent, limit=5, explicit=True)] == [a]


def test_a_name_followed_by_another_country_s_company_form_is_another_company():
    import uuid

    from services.web_intel.media import MentionMatcher
    from services.web_intel.names import company_aliases

    delta, siemens = uuid.uuid4(), uuid.uuid4()
    matcher = MentionMatcher(
        company_aliases(delta, registered_name="ΔΕΛΤΑ ΙΑΤΡΙΚΗ ΑΕ", trade_name="Delta Medical SA", legal_form="ΑΕ")
        + company_aliases(siemens, registered_name="SIEMENS HEALTHCARE GMBH", trade_name=None, legal_form="ΑΕ")
    )
    gulf = "Έχει υπογράψει συμφωνία διανομής με την Delta Medical Est. στα Ηνωμένα Αραβικά Εμιράτα."
    assert matcher.find(gulf) == []
    assert [m.entity_id for m in matcher.find("Σύμβαση με την Delta Medical για το νοσοκομείο.")] == [delta]
    assert [m.entity_id for m in matcher.find("Η Delta Medical A.E. ανέλαβε την προμήθεια.")] == [delta]
    # a company whose own name carries the form still matches with it
    assert [m.entity_id for m in matcher.find("Η Siemens Healthcare GmbH προμηθεύει τον αξονικό.")] == [siemens]


def test_a_lower_case_phrase_is_not_a_company_name():
    import uuid

    from services.web_intel.media import MentionMatcher
    from services.web_intel.names import company_aliases

    company = uuid.uuid4()
    matcher = MentionMatcher(company_aliases(company, registered_name="DIGITAL SYSTEM Ε.Ε.", legal_form="ΕΕ"))
    assert matcher.find("Patras Port: TALOS digital system to boost quality of freight transport") == []
    assert [m.entity_id for m in matcher.find("Η Digital System ανέλαβε τη συντήρηση.")] == [company]
