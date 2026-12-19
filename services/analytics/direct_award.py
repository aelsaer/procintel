"""Before the direct award: requests for funds that will most likely be given
to a supplier without a tender.

A buyer publishes its request for the money (αίτημα) before it buys. Most
small requests end in a direct award, and in some of those (6 to 31%, by
amount) the buyer publishes no invitation at all: it asks the suppliers it
knows. A company that wants to be asked has to tell the buyer before the
contract is signed.

Not every such request is worth the call. A call-off under a framework
agreement goes only to the agreement's members, so it is left out. A request
that repeats something the buyer bought before mostly goes to the earlier
supplier (services/analytics/repeat_purchase.py); it is listed after the
others, with that supplier named, unless the earlier supplier is the
workspace's own company, which comes first.

`direct_award_calibration.json` (from `scripts/backtest_direct_award.py`) says,
per amount band, how often such requests ended in a direct award, how often
without a public invitation, how many days after the request it was signed,
and how often a supplier new to the buyer got it. Only bands where a direct
award is the clear rule are used.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from services.alerts.evaluate import rule_matches
from services.analytics.odds import OPEN_FROM
from services.analytics.opportunity_scoring import profile_taxonomy_match_mode
from services.analytics.quality_gate import eligible_act_sql
from services.analytics.repeat_purchase import (
    LOOKBACK_DAYS,
    find_repeat,
    is_framework_call_off,
    load_earlier_contracts,
    repeat_odds,
)

CALIBRATION_PATH = Path(__file__).with_name("direct_award_calibration.json")

# Net amounts. Contracts under 2,500 euro need not be published, so below that
# nothing can be measured.
BAND_EDGES: tuple[int, ...] = (2_500, 5_000, 10_000, 20_000, 30_000, 60_000, 140_000)

# How long after the request a contract still counts as its outcome.
FOLLOW_DAYS = 120

# A band is used only where most signed requests became direct awards, over
# enough of them to trust the share.
MIN_DIRECT_PCT = 80.0
MIN_SIGNED = 500


def amount_band(amount_net: Decimal | float | None) -> str | None:
    """"5000-10000" style label, "140000+" for the top, None below the first edge."""
    if amount_net is None:
        return None
    value = float(amount_net)
    if value < BAND_EDGES[0]:
        return None
    for low, high in zip(BAND_EDGES, BAND_EDGES[1:]):
        if value < high:
            return f"{low}-{high}"
    return f"{BAND_EDGES[-1]}+"


@lru_cache(maxsize=1)
def load_calibration() -> dict[str, Any]:
    if not CALIBRATION_PATH.exists():
        return {}
    return json.loads(CALIBRATION_PATH.read_text(encoding="utf-8"))


def direct_bands(calibration: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """The amount bands where a request almost always ends in a direct award."""
    calibration = load_calibration() if calibration is None else calibration
    return {
        band: numbers for band, numbers in (calibration.get("bands") or {}).items()
        if numbers.get("signed", 0) >= MIN_SIGNED and (numbers.get("direct_pct") or 0) >= MIN_DIRECT_PCT
    }


def likely_direct_award(amount_net: Decimal | float | None, calibration: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """The measured numbers for a request of this amount, or None when a direct
    award is not the clear rule (or the amount is unknown)."""
    band = amount_band(amount_net)
    numbers = direct_bands(calibration).get(band) if band else None
    return {"band": band, **numbers} if numbers else None


# --- the list for a workspace ------------------------------------------------

CACHE_SECONDS = 3600
_CACHE_ENTRIES = 256
_CACHE: dict[str, tuple[float, list["DirectAwardWatch"]]] = {}

# A buyer's direct awards in the same CPV group over this many days.
BUYER_HISTORY_DAYS = 365


@dataclass(frozen=True)
class DirectAwardWatch:
    request_act_id: str
    process_id: str
    title: str | None
    buyer_id: str | None
    buyer_name: str | None
    amount: Decimal
    requested_on: date
    expected_from: date
    expected_to: date
    band: str
    direct_pct: float              # of signed requests this size, given by direct award
    uninvited_pct: float           # of those, given with no published invitation
    invite_days: int | None        # usual days from request to invitation
    new_supplier_pct_invited: float | None    # given to a supplier new to the buyer, with an invitation
    new_supplier_pct_uninvited: float | None  # ... and without one
    sample: int
    buyer_direct_awards: int
    buyer_suppliers: int
    top_supplier_name: str | None
    top_supplier_awards: int
    measured_since: str | None    # the requests the numbers come from
    measured_until: str | None
    top_supplier_is_you: bool = False
    # The buyer's earlier contract this request repeats, if any.
    earlier_signed_on: date | None = None
    earlier_supplier_names: tuple[str, ...] = ()
    earlier_is_you: bool = False
    # Of measured repeats in the request's CPV division (or all, when it has
    # too few), the share given to a supplier new to the buyer.
    repeat_new_supplier_pct: float | None = None
    repeat_scope: str | None = None

    @property
    def likely_current_supplier(self) -> bool:
        """It repeats another company's contract, and newcomers rarely get those."""
        return (
            self.earlier_signed_on is not None and not self.earlier_is_you
            and self.repeat_new_supplier_pct is not None and self.repeat_new_supplier_pct < OPEN_FROM
        )


_PROFILE = sa.text(
    """
    SELECT cpv_prefixes, keywords, excluded_cpv_prefixes, excluded_keywords,
           nuts_codes, municipality, amount_min, amount_max,
           ARRAY(SELECT DISTINCT identifier.entity_id::TEXT FROM entity_identifiers identifier
                  WHERE identifier.scheme = 'AFM' AND identifier.value_normalized = profile.company_afm
                    AND identifier.is_current ORDER BY 1) AS own_ids
    FROM business_profiles profile WHERE tenant_id = CAST(:tenant_id AS uuid)
    """
)

# The scoring run has already matched the workspace's field and region against
# every recent request (the radar); reading its result takes milliseconds where
# matching all requests again took 9 to 13 seconds (19 Dec 2026). The profile
# is still checked exactly below.
_CANDIDATES = sa.text(
    f"""
    WITH scored AS MATERIALIZED (
        SELECT score.process_id FROM opportunity_scores score
        WHERE score.tenant_id = CAST(:tenant_id AS UUID)
          AND score.profile_version = COALESCE((
              SELECT profile.classification_version FROM business_profiles profile
              WHERE profile.tenant_id = CAST(:tenant_id AS UUID)), 1)
    ), requested AS MATERIALIZED (
        SELECT DISTINCT ON (a.process_id)
               a.id, a.process_id, a.title, a.amount_net,
               COALESCE(a.amount_gross, a.amount_net) AS amount_gross,
               a.submission_date AS requested_on
        FROM scored JOIN procurement_acts a ON a.process_id = scored.process_id
        WHERE a.act_type = 'REQUEST' AND {eligible_act_sql("a")} AND a.submission_date IS NOT NULL
        ORDER BY a.process_id, a.submission_date, a.id
    )
    SELECT r.*, cpv.codes AS cpv_codes, cpv.main_codes AS main_cpv_codes, cpv.cpv_group,
           place.nuts_codes, place.location_names,
           process.buyer_entity_id AS buyer_id, buyer.canonical_name AS buyer_name
    FROM requested r
    JOIN procurement_processes process ON process.id = r.process_id
    LEFT JOIN entities buyer ON buyer.id = process.buyer_entity_id
    JOIN LATERAL (
        SELECT ARRAY_AGG(code.cpv_code ORDER BY code.cpv_code) AS codes,
               ARRAY_AGG(code.cpv_code ORDER BY code.cpv_code) FILTER (WHERE code.is_primary) AS main_codes,
               MIN(LEFT(code.cpv_code, 3)) FILTER (WHERE code.is_primary) AS cpv_group
        FROM act_cpv_codes code WHERE code.act_id = r.id
    ) cpv ON TRUE
    LEFT JOIN LATERAL (
        SELECT ARRAY_REMOVE(ARRAY_AGG(DISTINCT place.nuts_code), NULL) AS nuts_codes,
               ARRAY_REMOVE(ARRAY_AGG(DISTINCT COALESCE(place.municipality_name, place.place_text,
                                                        place.regional_unit_name, place.region_name)), NULL)
                   AS location_names
        FROM act_locations place WHERE place.act_id = r.id
    ) place ON TRUE
    WHERE r.requested_on BETWEEN CAST(:requested_from AS DATE) AND CAST(:requested_to AS DATE)
      AND r.amount_net >= CAST(:min_net AS NUMERIC) AND r.amount_net < CAST(:max_net AS NUMERIC)
      AND NOT EXISTS (
          SELECT 1 FROM procurement_acts later
          WHERE later.process_id = r.process_id AND later.is_current
            AND later.act_type IN ('NOTICE', 'TED_NOTICE', 'AWARD', 'CONTRACT')
      )
    """
)

# Who this buyer gave direct awards to in the same CPV group.
_BUYER_HISTORY = sa.text(
    f"""
    SELECT process.buyer_entity_id AS buyer_id, LEFT(code.cpv_code, 3) AS cpv_group,
           supplier.entity_id AS supplier_id, supplier_entity.canonical_name AS supplier_name,
           COUNT(DISTINCT a.process_id) AS awards
    FROM procurement_processes process
    JOIN procurement_acts a ON a.process_id = process.id
    JOIN act_cpv_codes code ON code.act_id = a.id AND code.is_primary
    JOIN act_parties supplier ON supplier.act_id = a.id AND supplier.party_role IN ('SUPPLIER', 'CONTRACTOR')
    JOIN entities supplier_entity ON supplier_entity.id = supplier.entity_id
    WHERE process.buyer_entity_id = ANY(CAST(:buyer_ids AS UUID[]))
      AND a.act_type = 'CONTRACT' AND {eligible_act_sql("a")}
      AND a.submission_date >= CAST(:since AS DATE)
      AND a.procedure_type LIKE '%πευθείας%'  -- "Απευθείας ανάθεση", without relying on Greek case folding
      AND supplier.entity_id <> process.buyer_entity_id
    GROUP BY 1, 2, 3, 4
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


def _band_limits(bands: dict[str, dict[str, Any]]) -> tuple[int, int]:
    lows, highs = [], []
    for band in bands:
        low, _, high = band.partition("-")
        lows.append(int(low.rstrip("+")))
        highs.append(int(high) if high else 10**12)
    return min(lows), max(highs)


async def direct_award_watch_for_tenant(
    conn: AsyncConnection, *, tenant_id: uuid.UUID, today: date, limit: int = 50,
    calibration: dict[str, Any] | None = None,
) -> list[DirectAwardWatch]:
    """Requests in the workspace's field and region that will most likely be
    given without a tender, while there is still time to contact the buyer.

    A request stays on the list until its usual signing window closes or the
    buyer publishes an invitation, award or contract for it. Only requests the
    last scoring run saw are listed, so the list is as fresh as the radar."""
    calibration = load_calibration() if calibration is None else calibration
    bands = direct_bands(calibration)
    measured = calibration.get("requests") or {}
    row = (await conn.execute(_PROFILE, {"tenant_id": str(tenant_id)})).mappings().first()
    if not bands or row is None or not (row["cpv_prefixes"] or row["keywords"]):
        return []
    filters = _profile_filters(dict(row))
    min_net, max_net = _band_limits(bands)
    longest = max(int(numbers["days_p75"]) for numbers in bands.values())
    params = {
        "tenant_id": str(tenant_id),
        "requested_from": today - timedelta(days=longest),
        "requested_to": today,
        "min_net": min_net,
        "max_net": max_net,
    }
    own_ids = frozenset(row["own_ids"] or ())
    key = json.dumps([params, filters, bands, sorted(own_ids)], default=str, sort_keys=True)
    cached = _CACHE.get(key)
    if cached is not None and cached[0] > time.monotonic():
        return cached[1][:limit]

    candidates = []
    for candidate in (await conn.execute(_CANDIDATES, params)).mappings():
        band = amount_band(candidate["amount_net"])
        numbers = bands.get(band) if band else None
        if numbers is None or candidate["requested_on"] + timedelta(days=int(numbers["days_p75"])) < today:
            continue
        if is_framework_call_off(candidate["title"]):
            continue  # only the agreement's members can get it
        context = {
            "title": candidate["title"], "cpv_codes": candidate["cpv_codes"] or [],
            "main_cpv_codes": candidate["main_cpv_codes"] or [], "nuts_codes": candidate["nuts_codes"] or [],
            "location_names": candidate["location_names"] or [], "amount_gross": candidate["amount_gross"],
            "buyer_id": None, "supplier_id": None,
        }
        if rule_matches(filters, context):
            candidates.append((candidate, band, numbers))

    history: dict[tuple[str, str], list[tuple[str, int, str]]] = {}
    earlier: dict[str, list] = {}
    buyer_ids = sorted({str(candidate["buyer_id"]) for candidate, _, _ in candidates if candidate["buyer_id"]})
    if buyer_ids:
        result = await conn.execute(_BUYER_HISTORY, {
            "buyer_ids": buyer_ids, "since": today - timedelta(days=BUYER_HISTORY_DAYS),
        })
        for past in result.mappings():
            history.setdefault((str(past["buyer_id"]), past["cpv_group"]), []).append(
                (past["supplier_name"], int(past["awards"]), str(past["supplier_id"])),
            )
        first_request = min(candidate["requested_on"] for candidate, _, _ in candidates)
        earlier = await load_earlier_contracts(
            conn, buyer_ids, since=first_request - timedelta(days=LOOKBACK_DAYS), until=today,
        )

    found: list[DirectAwardWatch] = []
    for candidate, band, numbers in candidates:
        past = sorted(
            history.get((str(candidate["buyer_id"]), candidate["cpv_group"]), []),
            key=lambda item: (-item[1], item[0] or ""),
        )
        repeat = find_repeat(
            candidate["title"], earlier.get(str(candidate["buyer_id"]), ()),
            before=candidate["requested_on"], process_id=str(candidate["process_id"]),
        )
        odds = repeat_odds((candidate["cpv_group"] or "")[:2] or None) if repeat else None
        found.append(DirectAwardWatch(
            request_act_id=str(candidate["id"]), process_id=str(candidate["process_id"]), title=candidate["title"],
            buyer_id=str(candidate["buyer_id"]) if candidate["buyer_id"] else None, buyer_name=candidate["buyer_name"],
            amount=candidate["amount_net"], requested_on=candidate["requested_on"],
            expected_from=candidate["requested_on"] + timedelta(days=int(numbers["days_p25"])),
            expected_to=candidate["requested_on"] + timedelta(days=int(numbers["days_p75"])),
            band=band, direct_pct=numbers["direct_pct"], uninvited_pct=numbers["uninvited_pct"],
            invite_days=numbers.get("invite_days_median"),
            new_supplier_pct_invited=numbers.get("new_supplier_pct_invited"),
            new_supplier_pct_uninvited=numbers.get("new_supplier_pct_uninvited"), sample=numbers["signed"],
            buyer_direct_awards=sum(item[1] for item in past), buyer_suppliers=len(past),
            top_supplier_name=past[0][0] if past else None, top_supplier_awards=past[0][1] if past else 0,
            measured_since=measured.get("since"), measured_until=measured.get("until"),
            top_supplier_is_you=bool(past) and past[0][2] in own_ids,
            earlier_signed_on=repeat.signed_on if repeat else None,
            earlier_supplier_names=repeat.supplier_names if repeat else (),
            earlier_is_you=bool(repeat) and bool(own_ids & set(repeat.supplier_ids)),
            repeat_new_supplier_pct=(odds or {}).get("new_supplier_pct"),
            repeat_scope=(odds or {}).get("scope"),
        ))
    # Its own renewals first, then the open ones, then those that most likely
    # stay with the earlier supplier; by closing date within each.
    found.sort(key=lambda item: (
        0 if item.earlier_is_you else 2 if item.likely_current_supplier else 1,
        item.expected_to, -(item.amount or 0),
    ))
    if len(_CACHE) >= _CACHE_ENTRIES:
        _CACHE.pop(next(iter(_CACHE)))
    _CACHE[key] = (time.monotonic() + CACHE_SECONDS, found)
    return found[:limit]
