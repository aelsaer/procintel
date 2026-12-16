"""Company aliases for matching names in web pages and news.

Greek company names come as "<distinctive part> <description> <legal form>",
and news usually cites only the distinctive part, often in quotes or capitals:
«ΑΚΤΩΡ», «ΑΒΑΞ». An alias is therefore one of

* the ΓΕΜΗ distinctive title (trade name), legal form removed;
* the registered name without its legal form.

Aliases that are too short, too common, or shared by two companies are
dropped. Sole traders are never matched: their name is a person's name.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .text import fold

# Folded legal-form tokens (after joining spelled-out letters: "Α Ε" -> "ΑΕ").
LEGAL_TOKENS = frozenset({
    "ΑΕ", "ΑΤΕ", "ΑΒΕΕ", "ΑΕΒΕ", "ΑΒΕΤΕ", "ΑΤΕΒΕ", "ΑΤΕΕ", "ΑΕΕ", "ΑΞΤΕ", "ΕΠΕ", "ΙΚΕ", "ΜΙΚΕ", "ΟΕ", "ΕΕ",
    "ΜΟΝ", "ΜΟΝΟΠΡΟΣΩΠΗ", "ΜΟΝΟΠΡΟΣΩΠΟΣ", "ΑΝΩΝΥΜΗ", "ΑΝΩΝΥΜΟΣ", "ΕΤΑΙΡΕΙΑ", "ΕΤΑΙΡΙΑ",
    "ΠΕΡΙΟΡΙΣΜΕΝΗΣ", "ΕΥΘΥΝΗΣ", "ΙΔΙΩΤΙΚΗ", "ΚΕΦΑΛΑΙΟΥΧΙΚΗ", "ΟΜΟΡΡΥΘΜΗ", "ΕΤΕΡΟΡΡΥΘΜΗ", "ΣΙΑ",
    "SA", "AE", "LTD", "LIMITED", "IKE", "PC", "EPE", "SINGLE", "MEMBER", "SMPC", "SMSA", "INC", "GMBH", "SRL", "SPA",
})
# Company forms of other countries. A name followed by one of these in the
# press is another company ("Delta Medical Est" in the Emirates is not Delta
# Medical SA), unless the company's own name carries the form (a Greek branch
# registered as "… GmbH"). Ambiguous English words (AS, AB, CO) are left out.
FOREIGN_FORMS = frozenset({
    "EST", "LLC", "FZE", "FZCO", "FZC", "GMBH", "INC", "CORP", "BV", "AG", "SRL", "SARL", "SAS", "PLC", "LLP",
    "PTY", "KFT", "DOO", "SRO", "OOO", "WLL", "BSC", "SAL", "SPA",
})
# Tokens that mark a company (not a person) when present in a registered name.
COMPANY_MARKERS = LEGAL_TOKENS - {"ΣΙΑ", "SINGLE", "MEMBER", "ΜΟΝ"}
# Folded legal forms that follow a distinctive name in running text.
TEXT_LEGAL_MARKERS = frozenset({
    "ΑΕ", "ΑΤΕ", "ΑΒΕΕ", "ΑΕΒΕ", "ΑΒΕΤΕ", "ΑΤΕΒΕ", "ΕΠΕ", "ΙΚΕ", "ΟΕ", "ΕΕ", "SA", "AE", "LTD", "IKE",
    "ΟΜΙΛΟΣ", "ΟΜΙΛΟΥ", "GROUP",
})
# Generic words that make poor single-word aliases.
COMMON_WORDS = frozenset(fold(word) for word in """
    ελλας ελλαδα ελληνικη ελληνικα εθνικη γενικη νεα νεος αθηνα αθηνων θεσσαλονικη κρητη κρητης
    αττικη αττικης μακεδονια ηπειρος θεσσαλια πελοποννησος αιγαιο ιονιο ολυμπος ολυμπιακη
    τεχνικη τεχνικες τεχνικα εμπορικη κατασκευαστικη κατασκευες κατασκευη μελετες μελετητικη
    συμβουλοι συμβουλευτικη υπηρεσιες προμηθειες εμποριο βιομηχανια ενεργεια ενεργειακη
    υγεια ιατρικη ιατρικα φαρμακα ασφαλεια ασφαλειες παιδεια εκπαιδευση τεχνολογια τεχνολογιες
    πληροφορικη λογισμικο συστηματα δικτυα επικοινωνιες ανάπτυξη αναπτυξη προοδος καινοτομια
    περιβαλλον ποιοτητα δημος δημου περιφερεια υπουργειο νοσοκομειο κεντρο ομιλος group
    ανατολη δυση βορρας νοτος ανατολικη δυτικη βορεια νοτια ηλιος θαλασσα γαια φως νερο αερας ελπιδα ζωη
    αλφα βητα γαμμα δελτα σιγμα ωμεγα διας ερμης απολλων ποσειδων ηρακλης πηγασος οριζων κυκλος πρισμα
    τριτων αιολος ιρις αστερας αστηρ ενωση συνεργασια πολη χωρα κοσμος δικτυο γεφυρα πυλη λιμανι
    services systems solutions technology technologies energy health medical hellas greece
    hellenic athens international global consulting engineering construction trading
""".split())

# Words that describe a company's activity rather than name it.
DESCRIPTOR_WORDS = frozenset(fold(word) for word in """
    τεχνικη τεχνικων εμπορικη βιομηχανικη βιοτεχνικη κατασκευαστικη τουριστικη ξενοδοχειακη εισαγωγικη
    εξαγωγικη συμβουλευτικη μελετητικη ναυτιλιακη ενεργειακη αναπτυξιακη κτηματικη επενδυτικη
    συμμετοχων εργων εργολαβικη υπηρεσιων προιοντων εμποριας εμποριου αντιπροσωπειων αντιπροσωπειες
    και ελλας hellas ελλαδος ελληνικη τεχνολογιας τεχνολογιων πληροφορικης κατασκευων
    holdings group industrial commercial technical trading
""".split())

# Common Greek first names (nominative and genitive), folded. A company alias
# that starts with one is a person's name ("ΠΑΥΛΟΣ ΑΡΝΑΟΥΤΗΣ Α.Ε."); in news
# it usually means the person, so it only matches with a legal form after it.
FIRST_NAMES = frozenset(fold(word) for word in """
    γεωργιος γεωργιου ιωαννης ιωαννη κωνσταντινος κωνσταντινου δημητριος δημητριου νικολαος νικολαου
    παναγιωτης παναγιωτη βασιλειος βασιλειου χρηστος χρηστου αθανασιος αθανασιου μιχαηλ ευαγγελος
    ευαγγελου σπυριδων σπυριδωνος αντωνιος αντωνιου αναστασιος αναστασιου θεοδωρος θεοδωρου ανδρεας
    ανδρεα χαραλαμπος χαραλαμπου παυλος παυλου ηλιας ηλια σταυρος σταυρου αλεξανδρος αλεξανδρου
    εμμανουηλ στυλιανος στυλιανου αποστολος αποστολου πετρος πετρου σωτηριος σωτηριου ελευθεριος
    ελευθεριου γρηγοριος γρηγοριου θεοδοσιος αριστειδης αριστειδη ευστρατιος ευστρατιου κυριακος
    κυριακου λαμπρος λαμπρου μαρκος μαρκου φωτιος φωτιου ζαχαριας ζαχαρια ιακωβος σαββας σαββα
    μαρια μαριας ελενη ελενης αικατερινη αικατερινης βασιλικη βασιλικης σοφια σοφιας αγγελικη
    αγγελικης γεωργια γεωργιας δημητρα δημητρας κωνσταντινα κωνσταντινας παρασκευη παρασκευης
    ιωαννα ιωαννας αννα αννας χριστινα χριστινας ειρηνη ειρηνης ευαγγελια ευαγγελιας αναστασια
    αναστασιας θεοδωρα θεοδωρας δεσποινα δεσποινας αλεξανδρα αλεξανδρας σταυρουλα σταυρουλας
    φωτεινη φωτεινης κυριακη κυριακης χρυσουλα χρυσουλας αθανασια αθανασιας παναγιωτα παναγιωτας
    γιαννης γιωργος νικος κωστας δημητρης βασιλης παναγιωτης θανασης μανωλης σπυρος τασος
""".split())

_ABBREVIATION = re.compile(r"\b(?:[A-ZΑ-Ω] ){1,4}[A-ZΑ-Ω]\b")


def join_spelled_letters(folded: str) -> str:
    """"Α Ε" -> "ΑΕ", "Ε Π Ε" -> "ΕΠΕ" (folding turns "Α.Ε." into "Α Ε")."""
    return _ABBREVIATION.sub(lambda m: m.group(0).replace(" ", ""), folded)


def name_tokens(value: str | None) -> list[str]:
    return join_spelled_letters(fold(value or "")).split()


def core_name(value: str | None) -> str:
    """Registered name without legal-form words, folded."""
    tokens = [token for token in name_tokens(value) if token not in LEGAL_TOKENS]
    while tokens and tokens[-1] in {"ΚΑΙ", "&"}:
        tokens.pop()
    while tokens and tokens[0] in {"ΚΑΙ", "&"}:
        tokens.pop(0)
    return " ".join(tokens)


def looks_like_company(name: str | None, *, legal_form: str | None = None) -> bool:
    """True when the name or the ΓΕΜΗ legal form says it is not a sole trader."""
    if legal_form:
        form = fold(legal_form)
        if "ΑΤΟΜΙΚΗ" in form:
            return False
        return True
    return any(token in COMPANY_MARKERS for token in name_tokens(name))


def acceptable_alias(alias: str) -> bool:
    tokens = alias.split()
    if not tokens:
        return False
    letters = sum(ch.isalpha() for ch in alias)
    if len(tokens) == 1:
        return letters >= 4 and alias not in COMMON_WORDS and not alias.isdigit()
    if all(token in COMMON_WORDS or len(token) <= 2 for token in tokens):
        return False
    return letters >= 6


@dataclass(frozen=True)
class Alias:
    entity_id: object
    tokens: tuple[str, ...]
    kind: str  # TRADE_NAME, REGISTERED_NAME or FIRST_WORD (registered name minus descriptors)
    person_like: bool = False  # reads like a person's name: needs a legal form after it
    own_forms: frozenset[str] = frozenset()  # FOREIGN_FORMS in the company's own names

    @property
    def text(self) -> str:
        return " ".join(self.tokens)

    @property
    def single(self) -> bool:
        return len(self.tokens) == 1


def person_like(tokens: tuple[str, ...]) -> bool:
    """First name plus surname (possibly with an initial), e.g. ΠΑΥΛΟΣ ΑΡΝΑΟΥΤΗΣ, Γ. ΠΑΠΑΔΟΠΟΥΛΟΣ."""
    if not 1 < len(tokens) <= 4:
        return False
    return tokens[0] in FIRST_NAMES or (len(tokens[0]) == 1 and tokens[1] not in DESCRIPTOR_WORDS)


def company_aliases(
    entity_id: object,
    *,
    registered_name: str | None,
    trade_name: str | None = None,
    legal_form: str | None = None,
    max_tokens: int = 8,
) -> list[Alias]:
    if not looks_like_company(registered_name, legal_form=legal_form):
        return []
    aliases: list[Alias] = []
    seen: set[str] = set()
    own_forms = frozenset(
        token for token in name_tokens(registered_name) + name_tokens(trade_name) if token in FOREIGN_FORMS)
    registered_core = core_name(registered_name)
    tokens = registered_core.split()
    first_word = tokens[0] if len(tokens) > 1 and all(token in DESCRIPTOR_WORDS for token in tokens[1:]) else None
    for kind, alias in (("TRADE_NAME", core_name(trade_name)), ("REGISTERED_NAME", registered_core),
                        ("FIRST_WORD", first_word)):
        if alias and alias not in seen and acceptable_alias(alias) and len(alias.split()) <= max_tokens:
            seen.add(alias)
            words = tuple(alias.split())
            aliases.append(Alias(entity_id, words, kind, person_like(words), own_forms))
    return aliases


def unique_aliases(aliases: list[Alias]) -> list[Alias]:
    """Drop any alias text claimed by more than one company."""
    owners: dict[str, set[object]] = {}
    for alias in aliases:
        owners.setdefault(alias.text, set()).add(alias.entity_id)
    return [alias for alias in aliases if len(owners[alias.text]) == 1]
