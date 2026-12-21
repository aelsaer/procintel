"""What is coming next: contracts a buyer may sign again around their anniversary.

A contract's end date does not tell when the buyer buys again: a window around
it sees a new award no more often than any other window (checked 18 Dec 2026).
Buyers do repeat many purchases yearly, services most of all. So the list shows
contracts in the workspace's field signed about a year ago, and beside each the
measured share of such contracts that were signed again around the same date,
measured again every week by the nightly cycle (services/analytics/recalibrate.py).
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from services.alerts.evaluate import rule_matches
from services.analytics import calibrations
from services.analytics.opportunity_scoring import candidate_taxonomy_scope, profile_taxonomy_match_mode
from services.analytics.quality_gate import eligible_act_sql

CALIBRATION_PATH = calibrations.FILES["coming_up"]

# Days after the signing date. "year" is the promise; the other two are the
# comparison that shows the promise means something.
WINDOWS: dict[str, tuple[int, int]] = {
    "year": (335, 395),
    "before": (275, 334),
    "half": (150, 210),
}

# A contract that runs well past its anniversary is not bought again then.
MAX_TERM_DAYS = WINDOWS["year"][1] + 30

_KINDS = {
    "Υπηρεσίες": "SERVICES",
    "Τεχνικές ή λοιπές συναφείς υπηρεσίες": "SERVICES",
    "Προμήθειες": "SUPPLIES",
    "Έργα": "WORKS",
    "Μελέτες": "STUDIES",
}


def contract_kind(contract_type: str | None) -> str:
    return _KINDS.get((contract_type or "").strip(), "OTHER")


def term_band(signed_on: date, end_date: date | None) -> str:
    """How long the contract runs: the yearly repeat is a property of yearly terms."""
    if end_date is None or end_date < signed_on:
        return "UNKNOWN"
    days = (end_date - signed_on).days
    if days < 120:
        return "SHORT"
    if days < 300:
        return "MONTHS"
    return "YEAR"


def load_calibration() -> dict[str, Any]:
    return calibrations.current("coming_up") or {}


# A group is shown only where the anniversary beats both comparison windows
# clearly; elsewhere the buyer buys in any month and a date would mislead.
MIN_LIFT = 1.5
MIN_CONTRACTS = 500
_TERM_MIN_DAYS = {"SHORT": 0, "MONTHS": 120, "YEAR": 300}


def timed_groups(calibration: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """`KIND/TERM` groups whose yearly repeat is a real timing signal."""
    calibration = load_calibration() if calibration is None else calibration
    shown = {}
    for group, numbers in (calibration.get("kinds") or {}).items():
        baseline = max(numbers.get("before_pct") or 0, numbers.get("half_pct") or 0)
        if numbers.get("contracts", 0) >= MIN_CONTRACTS and baseline > 0 and numbers["year_pct"] >= MIN_LIFT * baseline:
            shown[group] = numbers
    return shown


# The list changes at most daily; one profile's answer is kept for an hour
# (the key holds the profile's filters and the day, so an edit shows at once).
CACHE_SECONDS = 3600
_CACHE_ENTRIES = 256
_CACHE: dict[str, tuple[float, list[ComingUp]]] = {}


@dataclass(frozen=True)
class ComingUp:
    contract_act_id: str
    process_id: str
    title: str | None
    buyer_id: str | None
    buyer_name: str | None
    supplier_name: str | None
    supplier_count: int
    amount: Decimal | None
    signed_on: date
    end_date: date | None
    expected_from: date
    expected_to: date
    group: str
    signed_again_pct: float
    same_supplier_pct: float | None
    before_pct: float
    sample: int
    announced_process_id: str | None


_PROFILE = sa.text(
    """
    SELECT cpv_prefixes, keywords, excluded_cpv_prefixes, excluded_keywords,
           nuts_codes, municipality, amount_min, amount_max
    FROM business_profiles WHERE tenant_id = CAST(:tenant_id AS uuid)
    """
)

_CANDIDATES = sa.text(
    f"""
    WITH signed AS (
        SELECT a.id, a.process_id, a.title, a.end_date, a.amount_net,
               COALESCE(a.amount_gross, a.amount_net) AS amount_gross,
               a.submission_date AS signed_on,
               a.source_details->>'contract_type' AS contract_type
        FROM procurement_acts a
        WHERE a.act_type = 'CONTRACT' AND {eligible_act_sql("a")}
          AND a.submission_date BETWEEN CAST(:signed_from AS DATE) AND CAST(:signed_to AS DATE)
          AND a.source_details->>'contract_type' = ANY(CAST(:contract_types AS TEXT[]))
          AND a.amount_net > 0
          AND (a.end_date IS NULL
               OR a.end_date - a.submission_date
                  BETWEEN CAST(:min_term_days AS INTEGER) AND CAST(:max_term_days AS INTEGER))
          AND procintel_taxonomy_match(a.id, a.title, CAST(:cpv_likes AS TEXT[]),
                                       CAST(:keyword_patterns AS TEXT[]), FALSE)
          AND (CAST(:nuts_likes AS TEXT[]) = '{{}}' OR EXISTS (
              SELECT 1 FROM act_locations place WHERE place.act_id = a.id
                 AND UPPER(place.nuts_code) LIKE ANY(CAST(:nuts_likes AS TEXT[]))))
    )
    , candidate AS MATERIALIZED (
    SELECT s.*, cpv.codes AS cpv_codes, cpv.main_codes AS main_cpv_codes, cpv.cpv_class,
           place.nuts_codes, place.location_names,
           buyer.entity_id AS buyer_id, buyer_entity.canonical_name AS buyer_name,
           supplier.names AS supplier_names
    FROM signed s
    JOIN LATERAL (
        SELECT ARRAY_AGG(code.cpv_code ORDER BY code.cpv_code) AS codes,
               ARRAY_AGG(code.cpv_code ORDER BY code.cpv_code) FILTER (WHERE code.is_primary) AS main_codes,
               MIN(LEFT(code.cpv_code, 4)) FILTER (WHERE code.is_primary) AS cpv_class
        FROM act_cpv_codes code WHERE code.act_id = s.id
    ) cpv ON cpv.cpv_class IS NOT NULL
    JOIN LATERAL (
        SELECT party.entity_id FROM act_parties party
        WHERE party.act_id = s.id AND party.party_role IN ('BUYER', 'CONTRACTING_AUTHORITY')
        ORDER BY party.entity_id LIMIT 1
    ) buyer ON TRUE
    LEFT JOIN entities buyer_entity ON buyer_entity.id = buyer.entity_id
    LEFT JOIN LATERAL (
        SELECT ARRAY_AGG(DISTINCT supplier_entity.canonical_name) AS names
        FROM act_parties party JOIN entities supplier_entity ON supplier_entity.id = party.entity_id
        WHERE party.act_id = s.id AND party.party_role IN ('SUPPLIER', 'CONTRACTOR')
    ) supplier ON TRUE
    LEFT JOIN LATERAL (
        SELECT ARRAY_REMOVE(ARRAY_AGG(DISTINCT place.nuts_code), NULL) AS nuts_codes,
               ARRAY_REMOVE(ARRAY_AGG(DISTINCT COALESCE(place.municipality_name, place.place_text,
                                                        place.regional_unit_name, place.region_name)), NULL)
                   AS location_names
        FROM act_locations place WHERE place.act_id = s.id
    ) place ON TRUE
    ),
    -- The candidates' buyers' later contracts and notices, read once and
    -- matched to every candidate by a join. Checked per candidate, a big
    -- buyer's whole history was read again for each of its contracts: 447 s
    -- for 1,873 contracts on 21 Dec 2026. The later acts are read first and
    -- kept apart (MATERIALIZED): started from the buyers' parties instead, the
    -- planner fetched 2.2 M acts one by one (85 s). The date bounds here only
    -- narrow the read; the conditions that decide are the ones below, unchanged.
    later_contract_act AS MATERIALIZED (
        SELECT again.id, again.process_id, again.amount_net,
               COALESCE(again.submission_date, again.decision_date) AS signed_on
        FROM procurement_acts again
        WHERE again.act_type = 'CONTRACT' AND again.is_current
          AND (again.submission_date >= CAST(:signed_from AS DATE) + CAST(:before_from AS INTEGER)
               OR again.submission_date IS NULL)
    ),
    later_contract AS MATERIALIZED (
        SELECT party.entity_id AS buyer_id, LEFT(code.cpv_code, 4) AS cpv_class, again.process_id,
               again.amount_net, again.signed_on
        FROM later_contract_act again
        JOIN act_parties party ON party.act_id = again.id
             AND party.party_role IN ('BUYER', 'CONTRACTING_AUTHORITY')
        JOIN act_cpv_codes code ON code.act_id = again.id AND code.is_primary
        WHERE party.entity_id IN (SELECT buyer_id FROM candidate)
    ),
    later_notice_act AS MATERIALIZED (
        SELECT notice.id, notice.process_id, notice.publication_date
        FROM procurement_acts notice
        WHERE notice.act_type IN ('NOTICE', 'TED_NOTICE') AND notice.is_current
          AND notice.publication_date >= CAST(:signed_from AS DATE) + CAST(:before_from AS INTEGER)
    ),
    later_notice AS MATERIALIZED (
        SELECT party.entity_id AS buyer_id, LEFT(code.cpv_code, 4) AS cpv_class, notice.process_id,
               notice.publication_date
        FROM later_notice_act notice
        JOIN act_parties party ON party.act_id = notice.id
             AND party.party_role IN ('BUYER', 'CONTRACTING_AUTHORITY')
        JOIN act_cpv_codes code ON code.act_id = notice.id
        WHERE party.entity_id IN (SELECT buyer_id FROM candidate)
    ),
    signed_again AS (
        SELECT DISTINCT c.id
        FROM candidate c
        JOIN later_contract again ON again.buyer_id = c.buyer_id AND again.cpv_class = c.cpv_class
        WHERE again.process_id <> c.process_id
          AND again.amount_net BETWEEN c.amount_net / 2 AND c.amount_net * 2
          AND again.signed_on >= c.signed_on + CAST(:before_from AS INTEGER)
    ),
    announced AS (
        SELECT DISTINCT ON (c.id) c.id, notice.process_id
        FROM candidate c
        JOIN later_notice notice ON notice.buyer_id = c.buyer_id AND notice.cpv_class = c.cpv_class
        WHERE notice.process_id <> c.process_id
          AND notice.publication_date >= c.signed_on + CAST(:before_from AS INTEGER)
        ORDER BY c.id, notice.publication_date DESC, notice.process_id
    )
    SELECT candidate.*,
           candidate.id IN (SELECT id FROM signed_again) AS signed_again,
           announced.process_id AS announced_process_id
    FROM candidate
    LEFT JOIN announced ON announced.id = candidate.id
    """
)


def _profile_filters(profile: dict[str, Any]) -> dict[str, Any]:
    return {
        "cpv_prefixes": profile["cpv_prefixes"] or [],
        "keywords": profile["keywords"] or [],
        "excluded_cpv_prefixes": profile["excluded_cpv_prefixes"] or [],
        "excluded_keywords": profile["excluded_keywords"] or [],
        "taxonomy_match_mode": profile_taxonomy_match_mode(profile["cpv_prefixes"] or [], profile["keywords"] or []),
        "nuts_codes": profile["nuts_codes"] or [],
        "municipality": profile["municipality"],
        "amount_min": profile["amount_min"],
        "amount_max": profile["amount_max"],
    }


async def coming_up_for_tenant(
    conn: AsyncConnection, *, tenant_id: uuid.UUID, today: date, horizon_days: int = 90, limit: int = 50,
    calibration: dict[str, Any] | None = None,
) -> list[ComingUp]:
    """Contracts in the workspace's field and region that may be signed again soon.

    Empty when the workspace has no field yet or no group has a timing signal."""
    await calibrations.refresh_if_stale(conn)
    groups = timed_groups(calibration)
    row = (await conn.execute(_PROFILE, {"tenant_id": str(tenant_id)})).mappings().first()
    if not groups or row is None or not (row["cpv_prefixes"] or row["keywords"]):
        return []
    filters = _profile_filters(dict(row))
    cpv_likes, keyword_patterns = candidate_taxonomy_scope([SimpleNamespace(filters=filters)])
    kinds = {group.split("/")[0] for group in groups}
    bands = {group.split("/")[1] for group in groups}
    year_from, year_to = WINDOWS["year"]
    params = {
        "signed_from": today - timedelta(days=year_to),
        "signed_to": today + timedelta(days=horizon_days - year_from),
        "contract_types": [name for name, kind in _KINDS.items() if kind in kinds],
        "min_term_days": -1 if "UNKNOWN" in bands else min(_TERM_MIN_DAYS[band] for band in bands),
        "cpv_likes": cpv_likes,
        "keyword_patterns": keyword_patterns,
        "nuts_likes": [f"{str(code).strip().upper()}%" for code in filters["nuts_codes"] if str(code).strip()],
        "max_term_days": MAX_TERM_DAYS,
        "before_from": WINDOWS["before"][0],
    }
    key = json.dumps([params, filters, sorted(groups)], default=str, sort_keys=True)
    cached = _CACHE.get(key)
    if cached is not None and cached[0] > time.monotonic():
        return cached[1][:limit]
    found: list[ComingUp] = []
    for candidate in (await conn.execute(_CANDIDATES, params)).mappings():
        group = f"{contract_kind(candidate['contract_type'])}/{term_band(candidate['signed_on'], candidate['end_date'])}"
        if group not in groups or candidate["signed_again"]:
            continue
        context = {
            "title": candidate["title"], "cpv_codes": candidate["cpv_codes"] or [],
            "main_cpv_codes": candidate["main_cpv_codes"] or [], "nuts_codes": candidate["nuts_codes"] or [],
            "location_names": candidate["location_names"] or [], "amount_gross": candidate["amount_gross"],
            "buyer_id": None, "supplier_id": None,
        }
        if not rule_matches(filters, context):
            continue
        numbers = groups[group]
        suppliers = sorted(candidate["supplier_names"] or [])
        found.append(ComingUp(
            contract_act_id=str(candidate["id"]), process_id=str(candidate["process_id"]), title=candidate["title"],
            buyer_id=str(candidate["buyer_id"]) if candidate["buyer_id"] else None, buyer_name=candidate["buyer_name"],
            supplier_name=suppliers[0] if suppliers else None, supplier_count=len(suppliers),
            amount=candidate["amount_net"], signed_on=candidate["signed_on"], end_date=candidate["end_date"],
            expected_from=candidate["signed_on"] + timedelta(days=year_from),
            expected_to=candidate["signed_on"] + timedelta(days=year_to),
            group=group, signed_again_pct=numbers["year_pct"], same_supplier_pct=numbers.get("same_supplier_pct_of_year"),
            before_pct=numbers["before_pct"], sample=numbers["contracts"],
            announced_process_id=str(candidate["announced_process_id"]) if candidate["announced_process_id"] else None,
        ))
    found.sort(key=lambda item: (item.expected_from, -(item.amount or 0)))
    if len(_CACHE) >= _CACHE_ENTRIES:
        _CACHE.pop(next(iter(_CACHE)))
    _CACHE[key] = (time.monotonic() + CACHE_SECONDS, found)
    return found[:limit]
