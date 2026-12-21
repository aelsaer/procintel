"""Does this buyer pay, and do its contracts finish? Measured, with the
uncertainty stated.

ΚΗΜΔΗΣ payment records became common only in January 2026 (about 50,000 a
month since, under 10,000 a month before), so payments are measured on
contracts signed from then on. Contract changes and terminations are complete
from July 2025.

Payment links are incomplete: 95% of payments that sit apart from any contract
name no contract in the source at all (sample of 300, Sept 2026), so no
official reference can attach them. Each payment figure is therefore a range:
- low: contracts with a payment the source links to them;
- high: also counting payments from the buyer to the same supplier, in the
  same window, that the source links to no contract.
The truth is in between; neither end is a guess about a particular payment.

Only facts the source states count as "did not finish": a contract the source
marks «Λύση Σύμβασης». Cancellations «λόγω λανθασμένης καταχώρησης» are data
corrections and are left out everywhere.
"""
from __future__ import annotations

import json
import logging
import time
from bisect import bisect_left
import uuid
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from decimal import Decimal
from collections.abc import Callable
from typing import Any, Iterable

import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from services.analytics import calibrations

log = logging.getLogger(__name__)

PAYMENTS_FROM = date(2026, 1, 1)
CONTRACTS_FROM = date(2025, 7, 1)
PAY_WINDOW_DAYS = 90        # first payment within this many days of signing
PUBLISH_LAG_DAYS = 30       # a payment can be published this long after it is made
EARLY_DAYS = 7              # a payment recorded a few days before the signing date still counts
SETTLE_DAYS = 90            # paid in full by this many days after the contract ends
FULL_SHARE = Decimal("0.9")
MIN_CONTRACTS = 10
# A range wider than this many points says nothing about the buyer.
WIDE_POINTS = 40
# Terminations worth a warning: at least this many, and this share of contracts
# (nationally about 0.3%: 1,449 «Λύση Σύμβασης» in ~450,000 contracts, Dec 2026).
WARN_TERMINATED = 2
WARN_TERMINATED_PCT = 2.0
TERMINATED = "Λύση Σύμβασης"
DATA_CORRECTION = "λανθασμένης καταχώρησης"

CALIBRATION_PATH = calibrations.FILES["payment_record"]
CACHE_SECONDS = 3600
_CACHE: dict[tuple[str, date], tuple[float, "PaymentRecord"]] = {}
_CACHE_ENTRIES = 512


@dataclass(frozen=True)
class Range:
    low_n: int     # contracts that pass on payments the source links to them
    high_n: int    # ... also counting unlinked payments to the same supplier
    sample: int

    @property
    def low(self) -> float:
        return _pct(self.low_n, self.sample)

    @property
    def high(self) -> float:
        return _pct(self.high_n, self.sample)

    @property
    def wide(self) -> bool:
        """Too wide to say anything: most of the buyer's payments name no contract."""
        return self.high - self.low > WIDE_POINTS

    def text(self) -> str:
        low, high = round(self.low), round(self.high)
        return f"{low}%" if low == high else f"{low}–{high}%"


@dataclass(frozen=True)
class PaymentRecord:
    paid_in_time: Range | None      # first payment within 90 days of signing
    paid_in_full: Range | None      # ≥ 90% of the latest value paid by 90 days after the end
    contracts: int                  # contracts signed since CONTRACTS_FROM (corrections left out)
    amended: int
    extended: int
    raised: int
    terminated: int

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Contract:
    id: uuid.UUID
    process_id: uuid.UUID
    signed_on: date
    value: Decimal                  # the latest value, after amendments
    first_value: Decimal
    ends: date | None               # the latest end date, after amendments
    first_ends: date | None
    suppliers: frozenset[str]
    amendments: int = 0
    terminated: bool = False


@dataclass(frozen=True)
class Payment:
    on: date
    amount: Decimal
    process_id: uuid.UUID | None = None   # set for payments linked to a contract's process
    suppliers: frozenset[str] = frozenset()


# --- pure -------------------------------------------------------------------


def _pct(part: int, whole: int) -> float:
    return part * 100.0 / whole if whole else 0.0


def measure(contracts: Iterable[Contract], linked: Iterable[Payment], loose: Iterable[Payment],
            *, today: date, min_contracts: int = MIN_CONTRACTS) -> PaymentRecord:
    """The buyer's record. A figure on fewer than `min_contracts` contracts is
    None (pass 1 to keep every count, as the national sum does)."""
    contracts = list(contracts)
    by_process: dict[uuid.UUID, list[Payment]] = {}
    for payment in linked:
        if payment.process_id is not None:
            by_process.setdefault(payment.process_id, []).append(payment)
    # Unlinked payments by supplier, in date order. A payment to several
    # suppliers is found once per contract even if two of them match.
    by_supplier: dict[str, list[tuple[date, int, Payment]]] = {}
    for index, payment in enumerate(loose):
        for supplier in payment.suppliers:
            by_supplier.setdefault(supplier, []).append((payment.on, index, payment))
    for items in by_supplier.values():
        items.sort(key=lambda item: (item[0], item[1]))

    def loose_between(contract: Contract, start: date, end: date) -> list[Payment]:
        found: dict[int, Payment] = {}
        for supplier in contract.suppliers:
            items = by_supplier.get(supplier, ())
            at = bisect_left(items, (start, -1)) if items else 0
            while at < len(items) and items[at][0] <= end:
                found[items[at][1]] = items[at][2]
                at += 1
        return list(found.values())

    # Paid in time: signed since payments are published, long enough ago.
    timed = [c for c in contracts if PAYMENTS_FROM <= c.signed_on <= today - timedelta(
        days=PAY_WINDOW_DAYS + PUBLISH_LAG_DAYS) and c.value > 0]
    low = high = 0
    for contract in timed:
        start, end = contract.signed_on - timedelta(days=EARLY_DAYS), contract.signed_on + timedelta(days=PAY_WINDOW_DAYS)
        hit = any(start <= p.on <= end for p in by_process.get(contract.process_id, ()))
        low += hit
        high += hit or bool(loose_between(contract, start, end))
    paid_in_time = Range(low, high, len(timed)) if len(timed) >= min_contracts else None

    # Paid in full: ended long enough ago. A process with several contracts
    # is compared with all of them together.
    ended = [c for c in contracts if c.signed_on >= PAYMENTS_FROM and c.ends is not None and c.value > 0
             and PAYMENTS_FROM <= c.ends <= today - timedelta(days=SETTLE_DAYS) and not c.terminated]
    owed: dict[uuid.UUID, Decimal] = {}
    for contract in contracts:
        if contract.value > 0 and not contract.terminated:
            owed[contract.process_id] = owed.get(contract.process_id, Decimal(0)) + contract.value
    low = high = 0
    for contract in ended:
        paid = sum((p.amount for p in by_process.get(contract.process_id, ())), Decimal(0))
        need = owed[contract.process_id] * FULL_SHARE
        extra = sum((p.amount for p in loose_between(
            contract, contract.signed_on - timedelta(days=EARLY_DAYS), contract.ends + timedelta(days=SETTLE_DAYS))),
            Decimal(0))
        low += paid >= need
        high += paid + extra >= need
    paid_in_full = Range(low, high, len(ended)) if len(ended) >= min_contracts else None

    changed = [c for c in contracts if c.amendments]
    return PaymentRecord(
        paid_in_time=paid_in_time, paid_in_full=paid_in_full, contracts=len(contracts),
        amended=len(changed),
        extended=sum(1 for c in changed if c.ends and c.first_ends and c.ends > c.first_ends),
        raised=sum(1 for c in changed if c.value > c.first_value),
        terminated=sum(1 for c in contracts if c.terminated),
    )


def load_calibration() -> dict[str, Any] | None:
    return calibrations.current("payment_record")


def national(calibration: dict[str, Any] | None = None) -> PaymentRecord | None:
    data = calibration if calibration is not None else load_calibration()
    return record_from_dict(data["record"]) if data else None


def _month_year(day: date) -> str:
    months = ("Ιανουάριο", "Φεβρουάριο", "Μάρτιο", "Απρίλιο", "Μάιο", "Ιούνιο", "Ιούλιο", "Αύγουστο",
              "Σεπτέμβριο", "Οκτώβριο", "Νοέμβριο", "Δεκέμβριο")
    return f"{months[day.month - 1]} {day.year}"


def _n(count: int) -> str:
    return f"{count:,}".replace(",", ".")


def _share(part: int, whole: int) -> str:
    return f"{_pct(part, whole):.1f}%".replace(".", ",")


def describe(record: PaymentRecord, country: PaymentRecord | None = None) -> tuple[list[str], str]:
    """Sentences for the buyer answer, and the tone: WARN when the buyer is
    clearly worse than the country (its best case under the country's worst
    case) or ends contracts often; GOOD when it is clearly better; else UNKNOWN."""
    notes: list[str] = []
    worse = better = False
    ranged = False
    for label, mine, theirs in (
        ("Πρώτη πληρωμή μέσα σε 90 ημέρες από την υπογραφή", record.paid_in_time,
         country.paid_in_time if country else None),
        ("Εξοφλημένες ως σήμερα, από όσες έληξαν πριν από 3 μήνες και πάνω", record.paid_in_full,
         country.paid_in_full if country else None),
    ):
        if mine is None:
            continue
        if mine.wide:
            notes.append(f"{label}: δεν φαίνεται καθαρά, γιατί η πηγή σπάνια συνδέει τις πληρωμές του "
                         f"με σύμβαση (από {mine.text()}, {_n(mine.sample)} συμβάσεις).")
            continue
        ranged = ranged or round(mine.low) != round(mine.high)
        since = f"{_n(mine.sample)} συμβάσεις από τον {_month_year(PAYMENTS_FROM)}"
        versus = f"· σε όλη τη χώρα {theirs.text()}" if theirs else ""
        notes.append(f"{label}: {mine.text()} των συμβάσεών του ({since}{versus}).")
        if theirs and not theirs.wide:
            worse = worse or mine.high < theirs.low
            better = better or mine.low > theirs.high
    if ranged:
        notes.append("Το εύρος: από τις πληρωμές που η πηγή συνδέει με τη σύμβαση, ως και όσες πήγαν "
                     "στον ίδιο ανάδοχο χωρίς να δείχνουν σύμβαση.")
    if record.contracts >= MIN_CONTRACTS and record.amended:
        parts = []
        if record.extended:
            parts.append(f"παράταση σε {_n(record.extended)}")
        if record.raised:
            parts.append(f"αύξηση αξίας σε {_n(record.raised)}")
        detail = f" ({', '.join(parts)})" if parts else ""
        notes.append(f"Τροποποίησε {_n(record.amended)} από τις {_n(record.contracts)} συμβάσεις του από τον "
                     f"{_month_year(CONTRACTS_FROM)}{detail}.")
    if record.terminated:
        versus = (f"· σε όλη τη χώρα {_share(country.terminated, country.contracts)}"
                  if country and country.contracts else "")
        notes.append(f"Η πηγή καταγράφει «{TERMINATED}» σε {_n(record.terminated)} από τις {_n(record.contracts)} "
                     f"συμβάσεις του από τον {_month_year(CONTRACTS_FROM)} "
                     f"({_share(record.terminated, record.contracts)}{versus}).")
        if record.terminated >= WARN_TERMINATED and _pct(record.terminated, record.contracts) >= WARN_TERMINATED_PCT:
            worse = True
    tone = "WARN" if worse else "GOOD" if better else "UNKNOWN"
    return notes, tone


def record_from_dict(data: dict[str, Any]) -> PaymentRecord:
    return PaymentRecord(
        paid_in_time=Range(**data["paid_in_time"]) if data.get("paid_in_time") else None,
        paid_in_full=Range(**data["paid_in_full"]) if data.get("paid_in_full") else None,
        **{key: int(data[key]) for key in ("contracts", "amended", "extended", "raised", "terminated")},
    )


def add(records: Iterable[PaymentRecord]) -> PaymentRecord:
    """Counts summed over buyers: the country's record, same method."""
    def total(ranges: list[Range | None]) -> Range | None:
        present = [r for r in ranges if r is not None]
        if not present:
            return None
        return Range(sum(r.low_n for r in present), sum(r.high_n for r in present), sum(r.sample for r in present))

    records = list(records)
    return PaymentRecord(
        paid_in_time=total([r.paid_in_time for r in records]),
        paid_in_full=total([r.paid_in_full for r in records]),
        **{key: sum(getattr(r, key) for r in records)
           for key in ("contracts", "amended", "extended", "raised", "terminated")},
    )


# --- database ---------------------------------------------------------------

_CONTRACTS = sa.text("""
    SELECT c.id, c.process_id, COALESCE(c.submission_date, c.publication_date) AS signed_on,
           c.amount_net, c.end_date,
           ARRAY(SELECT ap.entity_id::text FROM act_parties ap
                 WHERE ap.act_id = c.id AND ap.party_role = 'SUPPLIER') AS suppliers,
           c.source_details->>'cancellation_type' AS cancellation_type,
           c.source_details->>'cancelled' = 'true' AS cancelled,
           later.value AS latest_value, later.ends AS latest_ends, later.n AS amendments, later.ended_by_source
    FROM procurement_processes p
    JOIN procurement_acts c ON c.process_id = p.id
    LEFT JOIN LATERAL (
        SELECT count(*) AS n,
               (array_agg(n.amount_net ORDER BY n.publication_date DESC, n.id) FILTER (WHERE n.amount_net > 0))[1] AS value,
               (array_agg(n.end_date ORDER BY n.publication_date DESC, n.id) FILTER (WHERE n.end_date IS NOT NULL))[1] AS ends,
               bool_or(n.source_details->>'cancellation_type' = :terminated) AS ended_by_source
        FROM act_links l JOIN procurement_acts n ON n.id = l.from_act_id
        WHERE l.to_act_id = c.id AND l.link_type = 'AMENDS' AND n.is_current
    ) later ON TRUE
    WHERE p.buyer_entity_id = :buyer AND c.act_type = 'CONTRACT' AND c.is_current
      AND COALESCE(c.submission_date, c.publication_date) >= :since
      AND NOT EXISTS (SELECT 1 FROM act_links l WHERE l.from_act_id = c.id AND l.link_type = 'AMENDS')
""")

_LINKED = sa.text("""
    SELECT pay.process_id, pay.publication_date AS on_date, COALESCE(pay.amount_net, 0) AS amount
    FROM procurement_acts pay
    WHERE pay.process_id = ANY(CAST(:processes AS uuid[])) AND pay.act_type = 'PAYMENT' AND pay.is_current
      AND pay.publication_date IS NOT NULL
      AND COALESCE(pay.source_details->>'cancelled', 'false') <> 'true'
      AND NOT EXISTS (SELECT 1 FROM act_links l WHERE l.link_type = 'CANCELS'
                      AND (l.to_act_id = pay.id OR l.from_act_id = pay.id))
""")

_LOOSE = sa.text("""
    SELECT pay.publication_date AS on_date, COALESCE(pay.amount_net, 0) AS amount,
           ARRAY(SELECT ap.entity_id::text FROM act_parties ap
                 WHERE ap.act_id = pay.id AND ap.party_role = 'SUPPLIER') AS suppliers
    FROM procurement_processes p
    JOIN procurement_acts pay ON pay.process_id = p.id
    WHERE p.buyer_entity_id = :buyer AND pay.act_type = 'PAYMENT' AND pay.is_current
      AND pay.publication_date >= :since
      AND COALESCE(pay.source_details->>'cancelled', 'false') <> 'true'
      AND NOT EXISTS (SELECT 1 FROM procurement_acts oc
                      WHERE oc.process_id = pay.process_id AND oc.act_type = 'CONTRACT' AND oc.is_current)
      AND NOT EXISTS (SELECT 1 FROM act_links l WHERE l.link_type = 'CANCELS'
                      AND (l.to_act_id = pay.id OR l.from_act_id = pay.id))
""")


def _contract(row: Any) -> Contract | None:
    if row.cancelled and DATA_CORRECTION in (row.cancellation_type or ""):
        return None
    if row.signed_on is None:
        return None
    first_value = row.amount_net if row.amount_net and row.amount_net > 0 else Decimal(0)
    return Contract(
        id=row.id, process_id=row.process_id, signed_on=row.signed_on,
        value=row.latest_value or first_value, first_value=first_value,
        ends=row.latest_ends or row.end_date, first_ends=row.end_date,
        suppliers=frozenset(row.suppliers or ()), amendments=int(row.amendments or 0),
        terminated=bool(row.cancelled and row.cancellation_type == TERMINATED) or bool(row.ended_by_source),
    )


_STORED = sa.text("""
    SELECT record FROM buyer_payment_records WHERE buyer_entity_id = :buyer AND computed_on = :today
""")

_STORE = sa.text("""
    INSERT INTO buyer_payment_records (buyer_entity_id, computed_on, record)
    VALUES (:buyer, :today, CAST(:record AS jsonb))
    ON CONFLICT (buyer_entity_id) DO UPDATE
    SET computed_on = EXCLUDED.computed_on, record = EXCLUDED.record, computed_at = now()
""")


async def measure_buyer(conn: AsyncConnection, buyer_id: uuid.UUID | str, *, today: date,
                        min_contracts: int = MIN_CONTRACTS) -> PaymentRecord:
    rows = (await conn.execute(_CONTRACTS, {
        "buyer": str(buyer_id), "since": CONTRACTS_FROM, "terminated": TERMINATED,
    })).all()
    contracts = [c for c in (_contract(row) for row in rows) if c is not None]
    processes = sorted({str(c.process_id) for c in contracts if c.signed_on >= PAYMENTS_FROM})
    linked = [Payment(row.on_date, row.amount, row.process_id) for row in (await conn.execute(
        _LINKED, {"processes": processes})).all()] if processes else []
    loose = [Payment(row.on_date, row.amount, None, frozenset(row.suppliers or ())) for row in (await conn.execute(
        _LOOSE, {"buyer": str(buyer_id), "since": PAYMENTS_FROM - timedelta(days=EARLY_DAYS)})).all()]
    return measure(contracts, linked, loose, today=today, min_contracts=min_contracts)


async def buyer_payment_record(conn: AsyncConnection, buyer_id: uuid.UUID | str, *,
                               today: date | None = None, use_cache: bool = True) -> PaymentRecord:
    """Today's record for the buyer: from memory, then from the table, else
    measured and kept (in its own short transaction, so a read-only request
    can still save it)."""
    await calibrations.refresh_if_stale(conn)
    today = today or date.today()
    key = (str(buyer_id), today)
    if use_cache:
        cached = _CACHE.get(key)
        if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
            return cached[1]
        stored = (await conn.execute(_STORED, {"buyer": str(buyer_id), "today": today})).scalar()
        if stored is not None:
            record = record_from_dict(stored)
            _remember(key, record)
            return record
    record = await measure_buyer(conn, buyer_id, today=today)
    if use_cache:
        try:
            async with conn.engine.begin() as write:
                await write.execute(_STORE, {"buyer": str(buyer_id), "today": today,
                                             "record": json.dumps(record.as_dict())})
        except SQLAlchemyError:
            log.warning("could not keep the payment record of buyer %s", buyer_id, exc_info=True)
        _remember(key, record)
    return record


def _remember(key: tuple[str, date], record: PaymentRecord) -> None:
    if len(_CACHE) >= _CACHE_ENTRIES:
        _CACHE.pop(next(iter(_CACHE)))
    _CACHE[key] = (time.monotonic(), record)


# --- the country's record --------------------------------------------------------

_BUYERS = sa.text("""
    SELECT DISTINCT p.buyer_entity_id
    FROM procurement_acts c JOIN procurement_processes p ON p.id = c.process_id
    WHERE c.act_type = 'CONTRACT' AND c.is_current AND p.buyer_entity_id IS NOT NULL
      AND COALESCE(c.submission_date, c.publication_date) >= :since
""")


async def measure_country(conn: AsyncConnection, *, today: date,
                          log_progress: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Every buyer with a contract since CONTRACTS_FROM, measured the way a
    buyer's answer is, and added up: the comparison each buyer is shown next to."""
    started = time.monotonic()
    buyers = [row[0] for row in (await conn.execute(_BUYERS, {"since": CONTRACTS_FROM})).all()]
    records = []
    for n, buyer in enumerate(buyers, 1):
        records.append(await measure_buyer(conn, buyer, today=today, min_contracts=1))
        if log_progress and n % 250 == 0:
            log_progress(f"{n}/{len(buyers)} buyers, {time.monotonic() - started:.0f} s")
    country = add(records)
    notes, _tone = describe(country)
    return {
        "as_of": today.isoformat(), "buyers": len(records), "payments_from": PAYMENTS_FROM.isoformat(),
        "contracts_from": CONTRACTS_FROM.isoformat(), "record": country.as_dict(), "summary": notes,
    }
