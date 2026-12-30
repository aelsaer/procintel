"""What changed on a tender, and what happened around it.

Facts only. Every entry has a date and an official source. Nothing here says
why something happened. Where the source itself states a reason (a
cancellation), it is quoted as the source's words, never paraphrased.

"Around it" means things that happened near the tender's dates: the buyer's
similar purchases, press articles that name the buyer or the winner, and the
winner's company status. They are shown side by side with the tender's own
events, so the reader can judge. They are not presented as causes.
"""
from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Iterable

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from services.analytics.bid_signals import euros
from services.intelligence.tender_brief import links_for_display_identifier

from .verdict import greek_day

TENDER, AROUND = "TENDER", "AROUND"
# A purchase by the same buyer in the same CPV group counts as similar when
# the titles are at least this alike (pg_trgm similarity). Checked on ITML's
# open tenders on 20 Dec 2026: from 0.3 up the matches were the same kind of
# work (maintenance of the same system, renewal of the same platform), below it
# they were mostly unrelated.
SIMILAR_TITLE = 0.3
SIMILAR_YEARS = 3
MAX_SIMILAR = 5
MEDIA_BEFORE_DAYS, MEDIA_AFTER_DAYS = 180, 90
MAX_REASON_CHARS = 240

NOTE = ("Δείχνουμε τι έγινε και πότε, από τις επίσημες εγγραφές. Δεν βγάζουμε συμπέρασμα για το γιατί· "
        "όπου η ίδια η πηγή γράφει λόγο, τον παραθέτουμε.")

LABELS = {
    "REQUEST": "Αίτημα (πρωτογενές)", "NOTICE": "Προκήρυξη", "AWARD": "Κατακύρωση",
    "CONTRACT": "Σύμβαση", "PAYMENT": "Πληρωμή", "TED_NOTICE": "Δημοσίευση στην ΕΕ (TED)",
    "DIAVGEIA_DECISION": "Απόφαση στη Διαύγεια",
}
# Greek article + noun in the accusative, for "Ακυρώθηκε η/το ...".
_THE = {
    "REQUEST": "το αίτημα", "NOTICE": "η προκήρυξη", "AWARD": "η κατακύρωση", "CONTRACT": "η σύμβαση",
    "PAYMENT": "η πληρωμή", "TED_NOTICE": "η δημοσίευση στην ΕΕ", "DIAVGEIA_DECISION": "η απόφαση",
}


@dataclass(frozen=True)
class Act:
    id: uuid.UUID
    act_type: str
    on: date | None
    title: str | None = None
    amount: Decimal | None = None
    deadline: datetime | None = None
    end_date: date | None = None
    adam: str | None = None
    cancelled_on: date | None = None
    cancellation: str | None = None  # the source's own words
    bids: int | None = None
    suppliers: tuple[str, ...] = ()


@dataclass(frozen=True)
class Payments:
    count: int
    total: Decimal
    first_on: date | None
    last_on: date | None


@dataclass(frozen=True)
class Similar:
    process_id: uuid.UUID
    title: str | None
    on: date
    cancelled: bool
    budget: Decimal | None
    awarded: Decimal | None
    suppliers: tuple[str, ...] = ()


@dataclass(frozen=True)
class Mention:
    on: date
    name: str
    domain: str
    title: str
    url: str


@dataclass(frozen=True)
class StatusChange:
    on: date
    name: str
    status: str


@dataclass(frozen=True)
class Event:
    on: date
    scope: str
    kind: str
    text: str
    adam: str | None = None
    url: str | None = None
    process_id: str | None = None
    # For the alerts on tracked tenders (services/alerts/tracked.py), not shown:
    # the act the event comes from, and what an amendment changed.
    act_id: uuid.UUID | None = None
    act_type: str | None = None
    changed: tuple[str, ...] = ()


_INTERNAL = ("act_id", "act_type", "changed")


@dataclass
class Changes:
    process_id: str
    changes: list[str]
    events: list[Event] = field(default_factory=list)
    note: str = NOTE

    def to_dict(self) -> dict[str, Any]:
        return {
            "process_id": self.process_id, "changes": self.changes, "note": self.note,
            "events": [{**{key: value for key, value in asdict(event).items() if key not in _INTERNAL},
                        "on": event.on.isoformat()} for event in self.events],
        }


# --- pure -------------------------------------------------------------------


def _day(value: date) -> str:
    return value.strftime("%d/%m/%Y")


def _month(value: date) -> str:
    return value.strftime("%m/%Y")


def _times(count: int) -> str:
    return "1 φορά" if count == 1 else f"{count} φορές"


def _names(names: Iterable[str], limit: int = 3) -> str:
    items = list(dict.fromkeys(name for name in names if name))
    if len(items) <= limit:
        return ", ".join(items)
    return f"{', '.join(items[:limit])} και {len(items) - limit} ακόμη"


def _quoted(title: str) -> str:
    """«title», with guillemets inside the title turned into plain quotes so they don't nest."""
    inner = " ".join(title.split()).replace("«", '"').replace("»", '"')
    return f"«{inner}»"


def _pct(new: Decimal, old: Decimal) -> str:
    change = (float(new) / float(old) - 1) * 100
    return f"{change:+.0f}%".replace("-", "−")


def source_words(kind: str | None, reason: str | None) -> str | None:
    """The cancellation type and reason exactly as the source gives them."""
    parts = [" ".join(str(part).split()) for part in (kind, reason) if part and str(part).strip()]
    if len(parts) == 2 and parts[0].casefold() == parts[1].casefold():
        parts = parts[:1]
    if not parts:
        return None
    text = " – ".join(f"«{part}»" for part in parts)
    return text if len(text) <= MAX_REASON_CHARS else f"{text[:MAX_REASON_CHARS - 1].rstrip()}…»"


def chains(acts: list[Act], amends: Iterable[tuple[uuid.UUID, uuid.UUID]]) -> list[list[Act]]:
    """Acts of one type linked by AMENDS, each chain ordered oldest first.

    A link (new, old) says `new` amends `old`. Most amendments are published
    the same day as the act they change, so the order comes from the links;
    dates only break ties between independent branches.
    """
    by_id = {act.id: act for act in acts}
    edges = [(new, old) for new, old in amends
             if new in by_id and old in by_id and new != old and by_id[new].act_type == by_id[old].act_type]
    parent: dict[uuid.UUID, uuid.UUID] = {}

    def root(node: uuid.UUID) -> uuid.UUID:
        while parent.get(node, node) != node:
            node = parent.get(node, node)
        return node

    for new, old in edges:
        parent.setdefault(new, new)
        parent.setdefault(old, old)
        parent[root(new)] = root(old)
    groups: dict[uuid.UUID, set[uuid.UUID]] = {}
    for node in parent:
        groups.setdefault(root(node), set()).add(node)
    result = []
    for members in groups.values():
        later = {node: {new for new, old in edges if old == node and new in members} for node in members}
        waiting = {node: sum(1 for new, _old in edges if new == node and _old in members) for node in members}
        ready = [node for node, count in waiting.items() if count == 0]
        ordered: list[Act] = []
        while ready:
            ready.sort(key=lambda node: (by_id[node].on or date.max, str(node)))
            node = ready.pop(0)
            ordered.append(by_id[node])
            for nxt in later[node]:
                waiting[nxt] -= 1
                if waiting[nxt] == 0:
                    ready.append(nxt)
        # A cycle in the links: fall back to dates for what is left.
        seen = {act.id for act in ordered}
        ordered += sorted((by_id[n] for n in members if n not in seen), key=lambda a: (a.on or date.max, str(a.id)))
        result.append(ordered)
    return sorted(result, key=lambda chain: (chain[0].on or date.max, str(chain[0].id)))


def _notice_differences(old: Act, new: Act) -> tuple[list[str], bool, bool]:
    parts: list[str] = []
    deadline = budget = False
    if old.deadline and new.deadline and greek_day(old.deadline) != greek_day(new.deadline):
        deadline = True
        parts.append(f"προθεσμία από {greek_day(old.deadline)} σε {greek_day(new.deadline)}")
    if old.amount is not None and new.amount is not None and old.amount != new.amount:
        budget = True
        parts.append(f"προϋπολογισμός από {euros(old.amount)} σε {euros(new.amount)}")
    return parts, deadline, budget


def _contract_differences(old: Act, new: Act) -> list[str]:
    parts = []
    if old.amount is not None and new.amount is not None and old.amount != new.amount:
        parts.append(f"αξία από {euros(old.amount)} σε {euros(new.amount)}")
    if old.end_date and new.end_date and old.end_date != new.end_date:
        parts.append(f"λήξη από {_day(old.end_date)} σε {_day(new.end_date)}")
    return parts


def _url(adam: str | None) -> str | None:
    return links_for_display_identifier("ADAM", adam)[0] if adam else None


def _event(act: Act, kind: str, text: str, on: date | None = None, changed: tuple[str, ...] = ()) -> Event | None:
    when = on or act.on
    if when is None:
        return None
    return Event(when, TENDER, kind, text, act.adam, _url(act.adam),
                 act_id=act.id, act_type=act.act_type, changed=changed)


def _first_text(act: Act) -> tuple[str, str]:
    label = LABELS.get(act.act_type, act.act_type)
    if act.act_type == "NOTICE":
        bits = [f"προϋπολογισμός {euros(act.amount)}" if act.amount is not None else "",
                f"προθεσμία {greek_day(act.deadline)}" if act.deadline else ""]
        detail = ", ".join(bit for bit in bits if bit)
        return "PUBLISHED", f"Δημοσιεύτηκε η προκήρυξη{': ' + detail if detail else ''}."
    if act.act_type == "AWARD":
        who = f" σε {_names(act.suppliers)}" if act.suppliers else ""
        price = f" με {euros(act.amount)}" if act.amount is not None else ""
        bids = ""
        if act.bids is not None:
            bids = " (1 προσφορά)" if act.bids == 1 else f" ({act.bids} προσφορές)"
        return "AWARDED", f"Κατακύρωση{who}{price}{bids}."
    if act.act_type == "CONTRACT":
        who = f" με {_names(act.suppliers)}" if act.suppliers else ""
        bits = [euros(act.amount) if act.amount is not None else "",
                f"λήξη {_day(act.end_date)}" if act.end_date else ""]
        detail = ", ".join(bit for bit in bits if bit)
        return "SIGNED", f"Υπογράφηκε σύμβαση{who}{': ' + detail if detail else ''}."
    if act.act_type == "REQUEST":
        return "REQUESTED", f"{label} του φορέα{': ' + euros(act.amount) if act.amount is not None else ''}."
    return act.act_type, f"{label}."


def _outcome(item: Similar) -> str:
    if item.cancelled:
        return "ακυρώθηκε"
    if item.suppliers:
        price = f" με {euros(item.awarded)}" if item.awarded is not None else ""
        return f"την πήρε {_names(item.suppliers, 2)}{price}"
    return "δεν έχει καταγραφεί ανάθεση"


def build_changes(
    process_id: uuid.UUID | str,
    acts: list[Act],
    *,
    amends: Iterable[tuple[uuid.UUID, uuid.UUID]] = (),
    cancels: Iterable[tuple[uuid.UUID, uuid.UUID]] = (),
    payments: Payments | None = None,
    similar: Iterable[Similar] = (),
    mentions: Iterable[Mention] = (),
    statuses: Iterable[StatusChange] = (),
) -> Changes:
    changes: list[str] = []
    events: list[Event] = []
    amends = list(amends)
    linked = chains(acts, amends)
    in_chain = {act.id for chain in linked for act in chain}
    by_id = {act.id: act for act in acts}

    # This tender's own cancellations first: they matter most.
    flagged = [act for act in acts if act.cancelled_on or act.cancellation]
    for act in flagged:
        words = f" Η πηγή γράφει: {act.cancellation}." if act.cancellation else ""
        text = f"Ακυρώθηκε {_THE.get(act.act_type, act.act_type)}" + (
            f" στις {_day(act.cancelled_on)}" if act.cancelled_on else "") + "."
        changes.append(text + words)
        event = _event(act, "CANCELLED", text + words, act.cancelled_on)
        if event:
            events.append(event)
    flagged_ids = {act.id for act in flagged}
    for canceller, target in cancels:
        if target in flagged_ids or canceller not in by_id or target not in by_id:
            continue
        what = by_id[target]
        text = f"Ακυρώθηκε {_THE.get(what.act_type, what.act_type)}" + (f" ({what.adam})" if what.adam else "") + "."
        changes.append(text)
        event = _event(by_id[canceller], "CANCELLED", text)
        if event:
            events.append(event)

    # Acts outside any amendment chain, and the first act of each chain.
    for act in acts:
        if act.id in in_chain:
            continue
        kind, text = _first_text(act)
        event = _event(act, kind, text)
        if event:
            events.append(event)

    contract_value = Decimal(0)
    # The budget as it stands: per notice chain, its latest version that
    # states one; then the most recent of those.
    stated = [next(act for act in reversed(chain) if act.amount is not None) for chain in linked
              if chain[0].act_type == "NOTICE" and any(act.amount is not None for act in chain)]
    stated += [act for act in acts if act.act_type == "NOTICE" and act.id not in in_chain and act.amount is not None]
    budget_now = max(stated, key=lambda act: act.on or date.min).amount if stated else None
    for chain in linked:
        first, last = chain[0], chain[-1]
        kind, text = _first_text(first)
        event = _event(first, kind, text)
        if event:
            events.append(event)
        moved = budget_changed = False
        for old, new in zip(chain, chain[1:]):
            changed: tuple[str, ...] = ()
            if first.act_type == "NOTICE":
                parts, deadline, budget = _notice_differences(old, new)
                changed = tuple(name for name, flag in (("deadline", deadline), ("budget", budget)) if flag)
                moved, budget_changed = moved or deadline, budget_changed or budget
                text = ("Τροποποίηση της προκήρυξης: " + ", ".join(parts) + "." if parts else
                        "Τροποποίηση της προκήρυξης, χωρίς αλλαγή σε προθεσμία ή προϋπολογισμό "
                        "στα δημοσιευμένα πεδία· δείτε την επίσημη εγγραφή.")
            elif first.act_type == "CONTRACT":
                parts = _contract_differences(old, new)
                text = ("Τροποποίηση της σύμβασης: " + ", ".join(parts) + "." if parts else
                        "Τροποποίηση της σύμβασης· δείτε την επίσημη εγγραφή.")
            else:
                label = LABELS.get(first.act_type, first.act_type).lower()
                price = (f": από {euros(old.amount)} σε {euros(new.amount)}"
                         if old.amount is not None and new.amount is not None and old.amount != new.amount else "")
                text = f"Τροποποίηση: {label}{price}."
            event = _event(new, "AMENDED", text, changed=changed)
            if event:
                events.append(event)
        count = len(chain) - 1
        if first.act_type == "NOTICE":
            if moved and first.deadline and last.deadline:
                if greek_day(first.deadline) == greek_day(last.deadline):
                    changes.append(f"Η προθεσμία άλλαξε με τροποποιήσεις και είναι ξανά {greek_day(last.deadline)} "
                                   f"(η προκήρυξη άλλαξε {_times(count)}).")
                else:
                    direction = "μετατέθηκε" if last.deadline >= first.deadline else "έγινε νωρίτερα"
                    changes.append(f"Η προθεσμία {direction} με τροποποίηση: από {greek_day(first.deadline)} "
                                   f"σε {greek_day(last.deadline)} (η προκήρυξη άλλαξε {_times(count)}).")
            if budget_changed and first.amount is not None and last.amount is not None and first.amount != last.amount:
                changes.append(f"Ο προϋπολογισμός άλλαξε με τροποποίηση: από {euros(first.amount)} "
                               f"σε {euros(last.amount)} ({_pct(last.amount, first.amount)}).")
            if not moved and not budget_changed:
                changes.append(f"Η προκήρυξη τροποποιήθηκε {_times(count)}, χωρίς αλλαγή σε προθεσμία "
                               "ή προϋπολογισμό στα δημοσιευμένα πεδία.")
        elif first.act_type == "CONTRACT":
            parts = _contract_differences(first, last)
            changes.append(f"Η σύμβαση τροποποιήθηκε {_times(count)}"
                           + (": " + ", ".join(parts) + "." if parts else "."))
        if last.act_type == "CONTRACT" and last.amount is not None:
            contract_value += last.amount
    for act in acts:
        if act.act_type == "CONTRACT" and act.id not in in_chain and act.amount is not None:
            contract_value += act.amount

    if payments and payments.count:
        share = (f" ({float(payments.total) / float(contract_value) * 100:.0f}% της αξίας της σύμβασης)"
                 if contract_value > 0 else "")
        if payments.first_on:
            events.append(Event(payments.first_on, TENDER, "PAID", "Πρώτη καταγεγραμμένη πληρωμή."))
        if payments.last_on:
            many = "1 πληρωμή" if payments.count == 1 else f"{payments.count} πληρωμές"
            events.append(Event(payments.last_on, TENDER, "PAID",
                                f"Πληρωμές ως εδώ: {euros(payments.total)} σε {many}{share}."))

    dates = [event.on for event in events]
    start = min(dates) if dates else None
    similar = sorted(similar, key=lambda item: item.on, reverse=True)
    for item in similar:
        title = _quoted(item.title) if item.title else "χωρίς τίτλο"
        budget = f", προϋπολογισμός {euros(item.budget)}" if item.budget is not None else ""
        events.append(Event(item.on, AROUND, "SIMILAR",
                            f"Παρόμοια αγορά του ίδιου φορέα: {title}{budget}· {_outcome(item)}.",
                            process_id=str(item.process_id)))
    earlier = [item for item in similar if start is None or item.on < start]
    if earlier:
        last_time = earlier[0]
        title = f", {_quoted(last_time.title)}" if last_time.title else ""
        text = (f"Την προηγούμενη φορά που ο φορέας αγόρασε κάτι παρόμοιο ({_month(last_time.on)}{title}): "
                f"{_outcome(last_time)}.")
        if budget_now is not None and last_time.budget:
            text += (f" Ο προϋπολογισμός ήταν {euros(last_time.budget)}· τώρα {euros(budget_now)} "
                     f"({_pct(budget_now, last_time.budget)}).")
        changes.append(text)
        cancelled = sum(1 for item in earlier if item.cancelled)
        if len(earlier) >= 2:
            changes.append(f"Τα τελευταία {SIMILAR_YEARS} χρόνια ο φορέας έκανε {len(earlier)} παρόμοιες αγορές"
                           + (f"· ακυρώθηκαν οι {cancelled}." if cancelled > 1 else
                              "· ακυρώθηκε η 1." if cancelled == 1 else "."))

    for mention in mentions:
        events.append(Event(mention.on, AROUND, "MEDIA",
                            f"Δημοσίευμα στο {mention.domain} που αναφέρει {mention.name}: {_quoted(mention.title)}.",
                            url=mention.url))
    for status in statuses:
        events.append(Event(status.on, AROUND, "COMPANY_STATUS",
                            f"Η κατάσταση της επιχείρησης {status.name} στο ΓΕΜΗ έγινε «{status.status}»."))

    order = {"REQUESTED": 0, "PUBLISHED": 1, "AMENDED": 2, "AWARDED": 3, "SIGNED": 4, "PAID": 5, "CANCELLED": 6}
    events.sort(key=lambda event: (event.on, order.get(event.kind, 9), event.text))
    return Changes(str(process_id), list(dict.fromkeys(changes)), events)


# --- database ---------------------------------------------------------------

_ACTS = sa.text("""
    SELECT a.id, a.act_type, COALESCE(a.publication_date, a.decision_date, a.submission_date) AS on_date,
           a.title, a.amount_net, a.submission_deadline, a.end_date,
           a.source_details->>'cancelled' = 'true' AS cancelled,
           a.source_details->>'cancellation_date' AS cancellation_date,
           a.source_details->>'cancellation_type' AS cancellation_type,
           a.source_details->>'cancellation_reason' AS cancellation_reason,
           a.source_details->>'bids_submitted' AS bids,
           (SELECT i.value_raw FROM act_identifiers i WHERE i.act_id = a.id AND i.scheme = 'ADAM'
            ORDER BY i.value_raw LIMIT 1) AS adam,
           ARRAY(SELECT e.canonical_name FROM act_parties ap JOIN entities e ON e.id = ap.entity_id
                 WHERE ap.act_id = a.id AND ap.party_role = 'SUPPLIER' ORDER BY e.canonical_name) AS suppliers,
           ARRAY(SELECT ap.entity_id FROM act_parties ap
                 WHERE ap.act_id = a.id AND ap.party_role = 'SUPPLIER') AS supplier_ids
    FROM procurement_acts a
    WHERE a.process_id = :process_id AND a.is_current AND a.act_type <> 'PAYMENT'
      AND procintel_act_is_analytics_eligible(a.id)
""")

_PAYMENTS = sa.text("""
    SELECT count(*) AS n, COALESCE(sum(a.amount_net), 0) AS total,
           min(COALESCE(a.publication_date, a.decision_date, a.submission_date)) AS first_on,
           max(COALESCE(a.publication_date, a.decision_date, a.submission_date)) AS last_on
    FROM procurement_acts a
    WHERE a.process_id = :process_id AND a.is_current AND a.act_type = 'PAYMENT'
      AND COALESCE(a.source_details->>'cancelled', 'false') <> 'true'
      AND NOT EXISTS (SELECT 1 FROM act_links l WHERE l.link_type = 'CANCELS'
                      AND (l.to_act_id = a.id OR l.from_act_id = a.id))
""")

_LINKS = sa.text("""
    SELECT link_type, from_act_id, to_act_id FROM act_links
    WHERE link_type IN ('AMENDS', 'CANCELS')
      AND from_act_id = ANY(CAST(:ids AS uuid[])) AND to_act_id = ANY(CAST(:ids AS uuid[]))
""")

_PROCESS = sa.text("""
    SELECT p.buyer_entity_id, COALESCE(p.normalized_title, lower(p.title)) AS title,
           COALESCE(p.primary_cpv_code,
                    (SELECT c.cpv_code FROM act_cpv_codes c JOIN procurement_acts a ON a.id = c.act_id
                     WHERE a.process_id = p.id AND a.is_current ORDER BY c.is_primary DESC, c.cpv_code LIMIT 1)) AS cpv
    FROM procurement_processes p WHERE p.id = :process_id
""")

_SIMILAR = sa.text("""
    SELECT r.process_id, p.title, COALESCE(r.notice_published_on, r.first_award_on, r.first_contract_on) AS on_date,
           r.cancelled, r.estimated_value_net, COALESCE(r.awarded_value_net, r.first_contract_value_net) AS awarded,
           ARRAY(SELECT e.canonical_name FROM entities e WHERE e.id = ANY(r.supplier_entity_ids)
                 ORDER BY e.canonical_name) AS suppliers
    FROM process_rollups r JOIN procurement_processes p ON p.id = r.process_id
    WHERE r.buyer_entity_id = :buyer AND r.cpv_prefix_4 = :cpv4 AND r.process_id <> :process_id
      AND p.merged_into_process_id IS NULL
      AND COALESCE(r.notice_published_on, r.first_award_on, r.first_contract_on) BETWEEN :start AND :end
      AND similarity(COALESCE(p.normalized_title, lower(p.title)), :title) >= :threshold
    ORDER BY on_date DESC LIMIT :limit
""")

_MENTIONS = sa.text("""
    SELECT DISTINCT ON (ar.id) ar.published_at::date AS on_date, e.canonical_name, ar.source_domain, ar.title, ar.url
    FROM media_mentions m JOIN media_articles ar ON ar.id = m.article_id JOIN entities e ON e.id = m.entity_id
    WHERE m.entity_id = ANY(CAST(:ids AS uuid[])) AND ar.published_at::date BETWEEN :start AND :end
    ORDER BY ar.id, m.confidence DESC
""")

_STATUSES = sa.text("""
    SELECT s.last_status_change, e.canonical_name, COALESCE(g.label_el, s.company_status) AS company_status
    FROM entity_company_snapshots s JOIN entities e ON e.id = s.entity_id
    LEFT JOIN gemi_company_statuses g ON g.code = s.company_status
    WHERE s.entity_id = ANY(CAST(:ids AS uuid[])) AND s.is_current
      AND s.company_status IS NOT NULL AND s.last_status_change BETWEEN :start AND :end
""")


def _stated(amount: Decimal | None) -> Decimal | None:
    """An amount the record states; 0 is how some records leave it out."""
    return amount if amount is not None and amount > 0 else None


def _int(value: Any) -> int | None:
    try:
        return int(float(value)) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _date(value: Any) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


@dataclass(frozen=True)
class TenderActs:
    acts: list[Act]
    amends: list[tuple[uuid.UUID, uuid.UUID]]
    cancels: list[tuple[uuid.UUID, uuid.UUID]]
    winners: list[uuid.UUID]


async def tender_acts(conn: AsyncConnection, process_id: uuid.UUID) -> TenderActs:
    """The tender's own acts (no payments) and the links between them."""
    rows = (await conn.execute(_ACTS, {"process_id": process_id})).all()
    acts = [Act(
        id=row.id, act_type=row.act_type, on=row.on_date, title=row.title, amount=_stated(row.amount_net),
        deadline=row.submission_deadline, end_date=row.end_date, adam=row.adam,
        cancelled_on=_date(row.cancellation_date) if row.cancelled else None,
        cancellation=source_words(row.cancellation_type, row.cancellation_reason) if row.cancelled else None,
        bids=_int(row.bids), suppliers=tuple(row.suppliers or ()),
    ) for row in rows]
    ids = [act.id for act in acts]
    links = (await conn.execute(_LINKS, {"ids": ids})).all() if ids else []
    return TenderActs(
        acts=acts,
        amends=[(row.from_act_id, row.to_act_id) for row in links if row.link_type == "AMENDS"],
        cancels=[(row.from_act_id, row.to_act_id) for row in links if row.link_type == "CANCELS"],
        winners=list(dict.fromkeys(sid for row in rows for sid in (row.supplier_ids or ()))),
    )


async def tender_changes(conn: AsyncConnection, process_id: uuid.UUID, *, today: date | None = None) -> Changes | None:
    today = today or date.today()
    process = (await conn.execute(_PROCESS, {"process_id": process_id})).first()
    if process is None:
        return None
    own = await tender_acts(conn, process_id)
    acts, winners = own.acts, own.winners
    paid = (await conn.execute(_PAYMENTS, {"process_id": process_id})).first()
    payments = Payments(paid.n, paid.total, paid.first_on, paid.last_on) if paid and paid.n else None

    dates = [act.on for act in acts if act.on]
    if payments:
        dates += [day for day in (payments.first_on, payments.last_on) if day]
    first, last = (min(dates), max(dates)) if dates else (today, today)
    similar: list[Similar] = []
    if process.buyer_entity_id and process.cpv and process.title:
        similar = [Similar(row.process_id, row.title, row.on_date, bool(row.cancelled), _stated(row.estimated_value_net),
                           _stated(row.awarded), tuple(row.suppliers or ())) for row in (await conn.execute(_SIMILAR, {
            "buyer": process.buyer_entity_id, "cpv4": process.cpv[:4], "process_id": process_id,
            "start": first - timedelta(days=365 * SIMILAR_YEARS),
            "end": min(today, first + timedelta(days=365 * SIMILAR_YEARS)),
            "title": process.title, "threshold": SIMILAR_TITLE, "limit": MAX_SIMILAR,
        })).all()]
    window = {"start": first - timedelta(days=MEDIA_BEFORE_DAYS), "end": min(today, last + timedelta(days=MEDIA_AFTER_DAYS))}
    watched = [sid for sid in ([process.buyer_entity_id] if process.buyer_entity_id else []) + winners]
    mentions = [Mention(row.on_date, row.canonical_name, row.source_domain, row.title, row.url)
                for row in (await conn.execute(_MENTIONS, {"ids": watched, **window})).all()] if watched else []
    statuses = [StatusChange(row.last_status_change, row.canonical_name, row.company_status)
                for row in (await conn.execute(_STATUSES, {"ids": winners, **window})).all()] if winners else []
    return build_changes(
        process_id, acts, amends=own.amends, cancels=own.cancels,
        payments=payments, similar=similar, mentions=mentions, statuses=statuses,
    )
