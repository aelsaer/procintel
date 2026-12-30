"""The company facts register: what the company has, entered once for every tender.

Public records only suggest a fact (registration from ΓΕΜΗ, turnover from the
filed accounts, public contracts, the workspace's certificate library). A
fact counts in the checks only after someone in the workspace confirms it.
A fact's content never changes: a correction retires it and adds a new one.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from .bid_journal import Money, Text
from .fact_check import euros
from .notices import eligible_act_sql

ATHENS = ZoneInfo("Europe/Athens")
Category = Literal[
    "CERTIFICATE", "TURNOVER", "STAFF", "REFERENCE", "GUARANTEE", "INSURANCE",
    "REGISTRATION", "EQUIPMENT", "DECLARATION", "OTHER",
]
# The public contracts offered as references, most recent first.
MAX_CONTRACTS = 100
# The role of a contract won with other companies.
JOINT_ROLE = "μέλος ένωσης"
_STATUS_LABELS = {"ACTIVE": "Ενεργή"}


def _today() -> date:
    return datetime.now(ATHENS).date()


class NewFact(BaseModel):
    """A fact the workspace enters itself. It counts at once."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)
    category: Category
    title: Text
    value: Text
    amount_eur: Money | None = None
    period_year: int | None = Field(default=None, ge=1900, le=2200)
    valid_from: date
    expires: date | None = None
    available_hours: int | None = Field(default=None, ge=0, le=1000000)
    completed_on: date | None = None
    role: Text | None = None
    # Staff: years of experience in the role. Reference: the company's share
    # of a joint contract, and whether the client was a public body.
    experience_years: int | None = Field(default=None, ge=0, le=70)
    share_pct: Decimal | None = Field(default=None, gt=0, le=100, max_digits=5, decimal_places=2)
    public_client: bool | None = None
    source_url: str | None = Field(default=None, max_length=2000)
    note: str | None = Field(default=None, max_length=1000)

    @field_validator("source_url")
    @classmethod
    def web_address(cls, value: str | None) -> str | None:
        if value and not value.lower().startswith(("https://", "http://")):
            raise ValueError("Η πηγή πρέπει να είναι διεύθυνση http(s).")
        return value or None

    @model_validator(mode="after")
    def complete(self) -> "NewFact":
        if self.expires and self.expires < self.valid_from:
            raise ValueError("Η λήξη είναι πριν από την έναρξη ισχύος.")
        if self.completed_on and self.completed_on > _today():
            raise ValueError("Η ολοκλήρωση δεν μπορεί να είναι στο μέλλον.")
        if self.category in {"TURNOVER", "GUARANTEE", "INSURANCE"} and self.amount_eur is None:
            raise ValueError("Δηλώστε το ποσό σε ευρώ.")
        if self.category == "TURNOVER" and self.period_year is None:
            raise ValueError("Δηλώστε τη χρήση (έτος) του κύκλου εργασιών.")
        if self.experience_years is not None and self.category != "STAFF":
            raise ValueError("Τα έτη εμπειρίας αφορούν στελέχη.")
        if (self.share_pct is not None or self.public_client is not None) and self.category != "REFERENCE":
            raise ValueError("Το ποσοστό συμμετοχής και ο δημόσιος φορέας αφορούν έργα.")
        return self


class Confirmation(BaseModel):
    """What a suggestion could not know, filled in when it is confirmed."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    completed_on: date | None = None
    role: Text | None = None
    expires: date | None = None
    # A contract the company won with others: its share.
    share_pct: Decimal | None = Field(default=None, gt=0, le=100, max_digits=5, decimal_places=2)

    @model_validator(mode="after")
    def past(self) -> "Confirmation":
        if self.completed_on and self.completed_on > _today():
            raise ValueError("Η ολοκλήρωση δεν μπορεί να είναι στο μέλλον.")
        return self


class FactError(Exception):
    """A request the register refuses, with the reason to show."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


# --- reading -----------------------------------------------------------------

_COLUMNS = """seq, category, title, value, amount_eur, period_year, valid_from, expires, available_hours,
    completed_on, role, experience_years, share_pct, public_client, status, source, source_ref, source_url, note,
    created_at, confirmed_at, retired_at"""


def _row(row: Any, today: date) -> dict[str, Any]:
    fact = dict(row)
    fact["in_force"] = fact["valid_from"] <= today and (fact["expires"] is None or fact["expires"] >= today)
    return fact


async def company_afm(conn: AsyncConnection, tenant: uuid.UUID) -> str | None:
    return (await conn.execute(
        sa.text("SELECT company_afm FROM business_profiles WHERE tenant_id = :tenant"), {"tenant": tenant},
    )).scalar()


async def list_facts(
    conn: AsyncConnection, tenant: uuid.UUID, afm: str, *, retired: bool = False,
) -> list[dict[str, Any]]:
    rows = (await conn.execute(
        sa.text(f"""
        SELECT {_COLUMNS} FROM company_facts
        WHERE tenant_id = :tenant AND company_afm = :afm AND (:retired OR status <> 'RETIRED')
        ORDER BY status = 'SUGGESTED' DESC, category, period_year DESC NULLS LAST, valid_from DESC, seq DESC
        """),
        {"tenant": tenant, "afm": afm, "retired": retired},
    )).mappings().all()
    today = _today()
    return [_row(row, today) for row in rows]


async def get_fact(conn: AsyncConnection, tenant: uuid.UUID, afm: str, seq: int) -> dict[str, Any]:
    row = (await conn.execute(
        sa.text(f"SELECT {_COLUMNS} FROM company_facts WHERE tenant_id = :tenant AND company_afm = :afm AND seq = :seq"),
        {"tenant": tenant, "afm": afm, "seq": seq},
    )).mappings().first()
    if row is None:
        raise FactError(404, "Δεν βρέθηκε το στοιχείο.")
    return _row(row, _today())


# --- suggestions from public records ------------------------------------------

_OWN_IDS = sa.text(
    """
    SELECT ARRAY(
        SELECT DISTINCT entity_id::TEXT FROM entity_identifiers
        WHERE scheme = 'AFM' AND value_normalized = :afm AND is_current
    )
    """
)

_REGISTRY = sa.text(
    """
    SELECT id, legal_form, company_status, gemi_number, gemi_registration_date, observed_at
    FROM entity_company_snapshots
    WHERE entity_id = ANY(CAST(:own_ids AS UUID[])) AND is_current
    ORDER BY observed_at DESC LIMIT 1
    """
)

_FINANCIALS = sa.text(
    """
    SELECT DISTINCT ON (fiscal_year) entity_id, fiscal_year, statement_year, turnover, document_url
    FROM company_financials
    WHERE entity_id = ANY(CAST(:own_ids AS UUID[])) AND turnover IS NOT NULL AND turnover >= 0
    ORDER BY fiscal_year DESC, statement_year DESC, read_at DESC
    """
)

_CONTRACTS = sa.text(
    f"""
    SELECT * FROM (
        SELECT DISTINCT ON (a.process_id) a.process_id, a.act_type, a.submission_date AS signed_on, a.title,
               COALESCE(a.amount_net, a.amount_gross) AS amount, a.amount_net IS NULL AS gross,
               buyer.canonical_name AS buyer_name,
               (SELECT count(DISTINCT other.entity_id) FROM act_parties other WHERE other.act_id = a.id
                  AND other.party_role IN ('SUPPLIER', 'CONTRACTOR')) AS contractors
        FROM act_parties party
        JOIN procurement_acts a ON a.id = party.act_id
        JOIN procurement_processes process ON process.id = a.process_id
        LEFT JOIN entities buyer ON buyer.id = process.buyer_entity_id
        WHERE party.entity_id = ANY(CAST(:own_ids AS UUID[])) AND party.party_role IN ('SUPPLIER', 'CONTRACTOR')
          AND a.act_type IN ('AWARD', 'CONTRACT') AND {eligible_act_sql("a")} AND a.submission_date IS NOT NULL
        ORDER BY a.process_id, (a.act_type = 'CONTRACT') DESC, a.submission_date DESC
    ) contract
    ORDER BY signed_on DESC LIMIT {MAX_CONTRACTS}
    """
)

_CERTIFICATES = sa.text(
    """
    SELECT id, title, certificate_type, issuer, reference_number, issued_at, expires_at, created_at, updated_at
    FROM tenant_certificates WHERE tenant_id = :tenant
    """
)

_SUGGEST = sa.text(
    """
    INSERT INTO company_facts (tenant_id, company_afm, category, title, value, amount_eur, period_year,
        valid_from, expires, role, public_client, status, source, source_ref, source_url)
    VALUES (:tenant, :afm, :category, :title, :value, :amount_eur, :period_year,
        :valid_from, :expires, :role, :public_client, 'SUGGESTED', :source, :source_ref, :source_url)
    ON CONFLICT (tenant_id, company_afm, source, source_ref) WHERE source <> 'MANUAL' DO NOTHING
    RETURNING seq
    """
)


def _clip(text: str, chars: int = 500) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= chars else text[: chars - 1].rstrip() + "…"


def _web(url: str | None) -> str | None:
    return url if url and url.lower().startswith(("https://", "http://")) and len(url) <= 2000 else None


def _day(value: Any) -> date:
    return value.astimezone(ATHENS).date() if isinstance(value, datetime) else value


def registry_fact(row: Any) -> dict[str, Any]:
    status = row["company_status"] or "άγνωστη"
    parts = [f"Κατάσταση: {_STATUS_LABELS.get(status, status)} ({status})" if status in _STATUS_LABELS
             else f"Κατάσταση: {status}"]
    if row["gemi_number"]:
        parts.append(f"αριθμός ΓΕΜΗ {row['gemi_number']}")
    if row["legal_form"]:
        parts.append(row["legal_form"])
    return dict(
        category="REGISTRATION", title="Εγγραφή στο ΓΕΜΗ", value=_clip(" · ".join(parts)),
        amount_eur=None, period_year=None,
        valid_from=row["gemi_registration_date"] or _day(row["observed_at"]), expires=None,
        source="GEMI_REGISTRY", source_ref=f"snapshot:{row['id']}", source_url=None,
    )


def turnover_fact(row: Any) -> dict[str, Any]:
    turnover = Decimal(str(row["turnover"]))
    return dict(
        category="TURNOVER", title=f"Κύκλος εργασιών {row['fiscal_year']}",
        value=f"{euros(turnover)} (ισολογισμός {row['statement_year']}, ΓΕΜΗ)",
        amount_eur=turnover, period_year=row["fiscal_year"],
        valid_from=date(row["fiscal_year"], 12, 31), expires=None,
        source="GEMI_FINANCIALS",
        # A restated or re-read figure is a new suggestion.
        source_ref=f"financials:{row['entity_id']}:{row['fiscal_year']}:{row['statement_year']}:{turnover}",
        source_url=_web(row["document_url"]),
    )


def contract_fact(row: Any) -> dict[str, Any]:
    act = "σύμβαση" if row["act_type"] == "CONTRACT" else "κατακύρωση"
    amount = None if row["amount"] is None else Decimal(str(row["amount"]))
    parts = [row["buyer_name"] or "άγνωστος φορέας", f"{act} {_day(row['signed_on']):%d/%m/%Y}"]
    if amount is not None:
        parts.append(euros(amount) + (" με ΦΠΑ" if row["gross"] else " χωρίς ΦΠΑ"))
    joint = (row.get("contractors") or 1) > 1
    return dict(
        category="REFERENCE", title=_clip(row["title"] or "Δημόσια σύμβαση"), value=_clip(" · ".join(parts)),
        amount_eur=amount, period_year=None, valid_from=_day(row["signed_on"]), expires=None,
        # A contract in ΚΗΜΔΗΣ has a public buyer. Won with others, the
        # company's share is for the owner to fill in.
        role=JOINT_ROLE if joint else None, public_client=True,
        source="KHMDHS_CONTRACT", source_ref=f"process:{row['process_id']}", source_url=None,
    )


def certificate_fact(row: Any) -> dict[str, Any]:
    start = row["issued_at"] or _day(row["created_at"])
    if row["expires_at"] and row["expires_at"] < start:
        start = row["expires_at"]
    parts = [row["certificate_type"]]
    if row["issuer"]:
        parts.append(row["issuer"])
    if row["reference_number"]:
        parts.append(f"αρ. {row['reference_number']}")
    return dict(
        category="CERTIFICATE", title=_clip(row["title"]), value=_clip(" · ".join(p for p in parts if p)),
        amount_eur=None, period_year=None, valid_from=start, expires=row["expires_at"],
        source="CERTIFICATE_LIBRARY",
        # An edited certificate (a renewal) is a new suggestion.
        source_ref=f"certificate:{row['id']}:{row['updated_at'].isoformat()}", source_url=None,
    )


async def suggest(conn: AsyncConnection, tenant: uuid.UUID, afm: str) -> list[int]:
    """Suggest what the public records say about the company. A source
    suggests each fact once: a dismissed suggestion does not come back."""
    own_ids = (await conn.execute(_OWN_IDS, {"afm": afm})).scalar() or []
    found: list[dict[str, Any]] = []
    if own_ids:
        registry = (await conn.execute(_REGISTRY, {"own_ids": own_ids})).mappings().first()
        if registry is not None:
            found.append(registry_fact(registry))
        found += [turnover_fact(row) for row in (await conn.execute(_FINANCIALS, {"own_ids": own_ids})).mappings()]
        found += [contract_fact(row) for row in (await conn.execute(_CONTRACTS, {"own_ids": own_ids})).mappings()]
    found += [certificate_fact(row) for row in (await conn.execute(_CERTIFICATES, {"tenant": tenant})).mappings()]
    added = []
    for fact in found:
        seq = (await conn.execute(_SUGGEST, dict(dict(role=None, public_client=None), **fact,
                                                 tenant=tenant, afm=afm))).scalar()
        if seq is not None:
            added.append(seq)
    return added


# --- changes ------------------------------------------------------------------

async def create(conn: AsyncConnection, tenant: uuid.UUID, afm: str, actor: uuid.UUID, fact: NewFact) -> int:
    """A fact the workspace enters counts at once: the author confirms it."""
    return (await conn.execute(
        sa.text("""
        INSERT INTO company_facts (tenant_id, company_afm, category, title, value, amount_eur, period_year,
            valid_from, expires, available_hours, completed_on, role, experience_years, share_pct, public_client,
            status, source, source_url, note, created_by, confirmed_by, confirmed_at)
        VALUES (:tenant, :afm, :category, :title, :value, :amount_eur, :period_year,
            :valid_from, :expires, :available_hours, :completed_on, :role, :experience_years, :share_pct,
            :public_client, 'CONFIRMED', 'MANUAL', :source_url, :note, :actor, :actor, clock_timestamp())
        RETURNING seq
        """),
        dict(fact.model_dump(), tenant=tenant, afm=afm, actor=actor),
    )).scalar_one()


async def confirm(
    conn: AsyncConnection, tenant: uuid.UUID, afm: str, actor: uuid.UUID, seq: int, extra: Confirmation,
) -> dict[str, Any]:
    fact = await get_fact(conn, tenant, afm, seq)
    if fact["status"] != "SUGGESTED":
        raise FactError(409, "Μόνο μια πρόταση επιβεβαιώνεται.")
    if extra.share_pct is not None and fact["category"] != "REFERENCE":
        raise FactError(422, "Το ποσοστό συμμετοχής αφορά έργα.")
    expires = extra.expires or fact["expires"]
    if expires and expires < fact["valid_from"]:
        raise FactError(422, "Η λήξη είναι πριν από την έναρξη ισχύος.")
    await conn.execute(
        sa.text("""
        UPDATE company_facts SET status = 'CONFIRMED', confirmed_by = :actor, confirmed_at = clock_timestamp(),
            completed_on = COALESCE(:completed_on, completed_on), role = COALESCE(:role, role),
            expires = COALESCE(:expires, expires), share_pct = COALESCE(:share_pct, share_pct)
        WHERE tenant_id = :tenant AND company_afm = :afm AND seq = :seq AND status = 'SUGGESTED'
        """),
        dict(extra.model_dump(), tenant=tenant, afm=afm, actor=actor, seq=seq),
    )
    return fact


async def retire(conn: AsyncConnection, tenant: uuid.UUID, afm: str, actor: uuid.UUID, seq: int) -> dict[str, Any]:
    """Withdraw a confirmed fact, or dismiss a suggestion."""
    fact = await get_fact(conn, tenant, afm, seq)
    if fact["status"] == "RETIRED":
        raise FactError(409, "Έχει ήδη αποσυρθεί.")
    await conn.execute(
        sa.text("""
        UPDATE company_facts SET status = 'RETIRED', retired_by = :actor, retired_at = clock_timestamp()
        WHERE tenant_id = :tenant AND company_afm = :afm AND seq = :seq AND status <> 'RETIRED'
        """),
        {"tenant": tenant, "afm": afm, "actor": actor, "seq": seq},
    )
    return fact
