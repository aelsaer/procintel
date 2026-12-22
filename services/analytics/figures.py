"""The measured figures as the help page shows them.

For each set (services/analytics/calibrations.py): what it is used for, the
period it was measured on and when, when it is measured next, how many cases
it rests on, and its main numbers in a sentence each. Nothing here is measured;
it only reads the figures in use.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from services.analytics import calibrations
from services.analytics.coming_up import timed_groups
from services.analytics.direct_award import direct_bands
from services.analytics.odds import FULL_HISTORY_MONTHS
from services.analytics.payment_record import (
    CONTRACTS_FROM,
    PAYMENTS_FROM,
    PaymentRecord,
    record_from_dict,
)
from services.analytics.payment_record import _month_year as month_year
from services.analytics.recalibrate import EVERY_DAYS, entry_tenders, next_due, sample_size

TITLES: dict[str, tuple[str, str]] = {
    "odds": (
        "Πόσο συχνά κερδίζει εταιρεία νέα για τον φορέα",
        "Η απάντηση «Μπορώ να κερδίσω;» και το κόστος προσφοράς ανά νίκη.",
    ),
    "coming_up": (
        "Συμβάσεις που υπογράφονται ξανά έναν χρόνο μετά",
        "Η λίστα «Τι έρχεται» και το ποσοστό δίπλα σε κάθε σύμβαση.",
    ),
    "direct_award": (
        "Τι ακολουθεί ένα αίτημα δαπάνης",
        "Οι αναθέσεις χωρίς διαγωνισμό που έρχονται και η απάντηση για αιτήματα.",
    ),
    "repeat_purchase": (
        "Ποιος παίρνει μια αγορά που επαναλαμβάνεται",
        "Η προειδοποίηση όταν ο φορέας αγόρασε το ίδιο πράγμα ξανά.",
    ),
    "payment_record": (
        "Πληρωμές και ολοκλήρωση συμβάσεων σε όλη τη χώρα",
        "Η σύγκριση στην απάντηση «Αξίζει αυτός ο φορέας;».",
    ),
}

_PROCEDURES = {"COMPETITIVE": "Διαγωνισμοί", "DIRECT": "Απευθείας αναθέσεις"}
_KINDS = {"SERVICES": "Υπηρεσίες", "SUPPLIES": "Προμήθειες", "WORKS": "Έργα", "STUDIES": "Μελέτες", "OTHER": "Λοιπές"}
_TERMS = {"SHORT": "διάρκεια έως 4 μήνες", "MONTHS": "διάρκεια 4–10 μηνών", "YEAR": "διάρκεια περίπου ενός έτους",
          "UNKNOWN": "χωρίς δηλωμένη διάρκεια"}


def _number(value: int | float) -> str:
    return f"{value:,.0f}".replace(",", ".")


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{round(value)}%"


def _euros(text: str) -> str:
    low, _, high = text.partition("-")
    if text.endswith("+"):
        return f"από {_number(int(text.rstrip('+')))} €"
    return f"{_number(int(low))}–{_number(int(high))} €"


def lines(name: str, data: dict[str, Any]) -> list[str]:
    """The main numbers of one measurement, a sentence each."""
    if name == "odds":
        found = []
        for entry in data.get("entries") or ():
            if entry.get("min_history_months", 0) < FULL_HISTORY_MONTHS or not entry.get("bands"):
                continue
            rates = [band["newcomer_pct"] for band in entry["bands"]]
            found.append(
                f"{_PROCEDURES.get(entry['procedures'], entry['procedures'])}: σε {_number(entry_tenders(entry))} "
                f"περιπτώσεις, εταιρεία νέα για τον φορέα κέρδισε από {_pct(min(rates))} έως {_pct(max(rates))}, "
                "ανάλογα με το πόσο ανοιχτή είναι η αγορά (οι μισές περιπτώσεις όρισαν τις βαθμίδες, "
                "οι άλλες μισές τις έλεγξαν)."
            )
            first = [band["newcomer_pct"] for band in entry.get("first_purchase_bands") or ()]
            if first:
                count = sum(band["tenders"] + (band.get("check_tenders") or 0) for band in entry["first_purchase_bands"])
                span = _pct(first[0]) if min(first) == max(first) else f"από {_pct(min(first))} έως {_pct(max(first))}"
                found.append(
                    f"Από αυτές, όπου ο φορέας ανέθετε τέτοιο αντικείμενο πρώτη φορά ({_number(count)} περιπτώσεις), "
                    f"εταιρεία νέα για τον φορέα κέρδισε {span}· αυτές μετρήθηκαν χωριστά."
                )
            found.extend(_track_record(entry))
        return found
    if name == "coming_up":
        groups = timed_groups(data)
        if not groups:
            return ["Καμία ομάδα συμβάσεων δεν υπογράφεται ξανά γύρω από την επέτειο πιο συχνά απ' ό,τι σε άλλους μήνες."]
        found = []
        for group, numbers in sorted(groups.items(), key=lambda item: -item[1]["year_pct"]):
            kind, term = group.split("/")
            other = max(numbers.get("before_pct") or 0, numbers.get("half_pct") or 0)
            found.append(
                f"{_KINDS.get(kind, kind)}, {_TERMS.get(term, term)}: {_pct(numbers['year_pct'])} υπογράφηκαν ξανά "
                f"γύρω από την επέτειο, έναντι {_pct(other)} σε άλλους μήνες ({_number(numbers['contracts'])} συμβάσεις)."
            )
        return found
    if name == "direct_award":
        return [
            f"{_euros(band)}: {_pct(numbers.get('direct_pct'))} έγιναν απευθείας ανάθεση, "
            f"{_pct(numbers.get('uninvited_pct'))} από αυτές χωρίς δημοσιευμένη πρόσκληση· "
            f"υπογραφή συνήθως {numbers.get('days_median', '—')} ημέρες μετά το αίτημα."
            for band, numbers in direct_bands(data).items()
        ]
    if name == "repeat_purchase":
        overall = data.get("overall") or {}
        if not overall.get("cases"):
            return []
        return [
            f"{_pct(overall.get('repeat_pct'))} των απευθείας αναθέσεων επαναλαμβάνουν παλαιότερη σύμβαση του φορέα· "
            f"ο προηγούμενος προμηθευτής την πήρε ξανά στο {_pct(overall.get('same_supplier_pct'))}, "
            f"προμηθευτής νέος για τον φορέα στο {_pct(overall.get('new_supplier_pct'))} "
            f"(στις υπόλοιπες αναθέσεις: {_pct(overall.get('others_new_pct'))})."
        ]
    if name == "payment_record":
        return _country_lines(record_from_dict(data["record"])) if data.get("record") else []
    raise ValueError(name)


def _country_lines(record: PaymentRecord) -> list[str]:
    found = []
    since_payments = f"από τον {month_year(PAYMENTS_FROM)}"
    if record.paid_in_time:
        found.append(f"Πρώτη πληρωμή μέσα σε 90 ημέρες από την υπογραφή: {record.paid_in_time.text()} των συμβάσεων "
                     f"({_number(record.paid_in_time.sample)} συμβάσεις {since_payments}).")
    if record.paid_in_full:
        found.append(f"Εξοφλημένες ως σήμερα, από όσες έληξαν πριν από 3 μήνες και πάνω: {record.paid_in_full.text()} "
                     f"({_number(record.paid_in_full.sample)} συμβάσεις {since_payments}).")
    if found:
        found.append("Το εύρος: από τις πληρωμές που η πηγή συνδέει με τη σύμβαση, ως και όσες πήγαν στον ίδιο "
                     "ανάδοχο χωρίς να δείχνουν σύμβαση.")
    if record.contracts:
        since_contracts = f"από τον {month_year(CONTRACTS_FROM)}"
        found.append(f"Τροποποιήθηκαν {_number(record.amended)} από τις {_number(record.contracts)} συμβάσεις "
                     f"{since_contracts} (παράταση σε {_number(record.extended)}, αύξηση αξίας σε {_number(record.raised)}).")
        share = f"{100 * record.terminated / record.contracts:.1f}%".replace(".", ",")
        found.append(f"Η πηγή καταγράφει «Λύση Σύμβασης» σε {_number(record.terminated)} από τις "
                     f"{_number(record.contracts)} συμβάσεις ({share}).")
    return found


_VERDICTS = (("GO", "«Ναι»"), ("GO_WITH_PARTNER", "«Ναι, με συνεργάτη»"), ("CONSIDER", "«Θέλει σκέψη»"),
             ("SKIP", "«Όχι»"))


def _track_record(entry: dict[str, Any]) -> list[str]:
    """How the verdict did on the measured sample, for a company new to the buyer."""
    verdicts = entry.get("verdicts") or {}
    parts = [f"{label} {_pct(verdicts[key]['newcomer_won_pct'])} από {_number(verdicts[key]['tenders'])}"
             for key, label in _VERDICTS if key in verdicts]
    found = [f"Έλεγχος στο ίδιο δείγμα, πόσο συχνά κέρδισε εταιρεία νέα για τον φορέα όπου η απάντηση ήταν: "
             f"{', '.join(parts)}."] if parts else []
    same = (entry.get("rules") or {}).get("SAME_WINNER") or {}
    if same.get("incumbent_kept_pct") is not None:
        found.append(f"Όπου ο λόγος ήταν ότι κερδίζει συνεχώς η ίδια εταιρεία, εκείνη κέρδισε ξανά το "
                     f"{_pct(same['incumbent_kept_pct'])} από {_number(same['incumbent_known'])}.")
    return found


def _made_on(data: dict[str, Any]) -> str | None:
    """The date a shipped file was measured on, in whichever key it keeps it."""
    for key in ("made_at", "as_of", "computed_on"):
        if data.get(key):
            return str(data[key])
    dates = [entry.get("computed_on") for entry in data.get("entries") or () if entry.get("computed_on")]
    return max(dates) if dates else None


def _file_period(name: str, data: dict[str, Any]) -> tuple[str | None, str | None]:
    if name == "coming_up":
        anchors = data.get("anchors") or {}
        return anchors.get("since"), anchors.get("until")
    if name in ("direct_award", "repeat_purchase"):
        requests = data.get("requests") or {}
        return requests.get("since"), requests.get("until")
    if name == "payment_record":
        return data.get("contracts_from"), data.get("as_of")
    entries = [entry for entry in data.get("entries") or () if entry.get("min_history_months", 0) >= FULL_HISTORY_MONTHS]
    return (min((e["awarded_from"] for e in entries), default=None),
            max((e["awarded_until"] for e in entries), default=None))


def _iso(value: date | datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def listing() -> list[dict[str, Any]]:
    """Every measured set in use, for the help page."""
    items = []
    for name in calibrations.NAMES:
        found = calibrations.in_use(name)
        title, used_for = TITLES[name]
        item: dict[str, Any] = {
            "name": name, "title": title, "used_for": used_for, "every_days": EVERY_DAYS[name],
            "source": None, "measured_on": None, "period_from": None, "period_to": None,
            "next_measurement": None, "runs": 0, "sample": 0, "lines": [],
        }
        if found is not None:
            item.update(source=found.source, sample=sample_size(name, found.data), lines=lines(name, found.data),
                        runs=found.runs)
            if found.source == calibrations.DATABASE:
                due = next_due(name, found.computed_at)
                item.update(
                    measured_on=_iso(found.computed_at), period_from=_iso(found.period_from),
                    period_to=_iso(found.period_to), next_measurement=_iso(due),
                )
            else:
                period_from, period_to = _file_period(name, found.data)
                item.update(measured_on=_made_on(found.data), period_from=period_from, period_to=period_to)
        items.append(item)
    return items
