"""Load what `verdict.decide` needs for one tender and one workspace."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Iterable

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from services.analytics.opportunity_scoring import profile_taxonomy_match_mode
from services.analytics.quality_gate import eligible_act_sql

from .verdict import TenderFacts, profile_fit

_PROFILE = sa.text(
    """
    SELECT cpv_prefixes, keywords, excluded_cpv_prefixes, excluded_keywords,
           nuts_codes, municipality, amount_min, amount_max,
           (SELECT feedback.label FROM opportunity_relevance_feedback feedback
             WHERE feedback.tenant_id = profile.tenant_id
               AND feedback.process_id = CAST(:process_id AS uuid)
               AND feedback.profile_version = profile.classification_version) AS feedback
    FROM business_profiles profile
    WHERE profile.tenant_id = CAST(:tenant_id AS uuid)
    """
)

_TENDER = sa.text(
    f"""
    WITH act AS MATERIALIZED (
        SELECT a.id, a.act_type, a.submission_deadline,
               COALESCE(a.decision_date, a.publication_date, a.submission_date) AS happened_on
        FROM procurement_acts a
        WHERE a.process_id = CAST(:process_id AS uuid) AND {eligible_act_sql("a")}
    ),
    completed AS (
        SELECT act.id, act.act_type, act.happened_on
        FROM act
        WHERE act.act_type IN ('AWARD', 'CONTRACT', 'PAYMENT')
          AND (act.happened_on IS NULL OR act.happened_on <= CURRENT_DATE)
    )
    SELECT
        (SELECT ARRAY_AGG(DISTINCT code.cpv_code)
           FROM act JOIN act_cpv_codes code ON code.act_id = act.id) AS cpv_codes,
        (SELECT ARRAY_AGG(DISTINCT place.nuts_code) FILTER (WHERE place.nuts_code IS NOT NULL)
           FROM act JOIN act_locations place ON place.act_id = act.id) AS nuts_codes,
        (SELECT ARRAY_REMOVE(ARRAY_AGG(DISTINCT COALESCE(
                    place.municipality_name, place.place_text, place.regional_unit_name, place.region_name)), NULL)
           FROM act JOIN act_locations place ON place.act_id = act.id) AS location_names,
        (SELECT MAX(act.submission_deadline) FROM act
          WHERE act.act_type IN ('REQUEST', 'APPROVED_REQUEST', 'NOTICE')) AS last_deadline,
        EXISTS (SELECT 1 FROM completed) AS awarded,
        (SELECT MIN(completed.happened_on) FROM completed
          WHERE completed.act_type IN ('AWARD', 'CONTRACT')) AS awarded_on,
        (SELECT ARRAY_AGG(DISTINCT winner.canonical_name)
           FROM completed
           JOIN act_parties party ON party.act_id = completed.id
                AND party.party_role IN ('SUPPLIER', 'CONTRACTOR')
           JOIN entities winner ON winner.id = party.entity_id) AS winners,
        COALESCE((SELECT rollup.cancellation_known AND rollup.cancelled
                    FROM process_rollups rollup
                   WHERE rollup.process_id = CAST(:process_id AS uuid)), FALSE) AS cancelled
    """
)


async def load_tender_facts(
    conn: AsyncConnection,
    *,
    process_id: uuid.UUID,
    tenant_id: uuid.UUID,
    title: str | None,
    budget: Decimal | None,
    deadline: datetime | None,
    requirements: Iterable[dict[str, Any]],
    now: datetime | None = None,
) -> TenderFacts:
    params = {"process_id": str(process_id), "tenant_id": str(tenant_id)}
    row = (await conn.execute(_PROFILE, params)).mappings().first()
    profile = dict(row) if row is not None else None
    if profile is not None:
        profile["taxonomy_match_mode"] = profile_taxonomy_match_mode(
            profile["cpv_prefixes"] or [], profile["keywords"] or [],
        )
    tender = (await conn.execute(_TENDER, {"process_id": str(process_id)})).mappings().one()
    field_match, region_match = profile_fit(
        profile, title=title, cpv_codes=tender["cpv_codes"] or (), nuts_codes=tender["nuts_codes"] or (),
        location_names=tender["location_names"] or (),
    )
    if profile is not None and profile["feedback"] == "RELEVANT":
        field_match = True  # the owner said so; that outranks the CPV codes
    winners = [" ".join(str(name).replace(",", " ").split()) for name in tender["winners"] or ()]
    return TenderFacts(
        now=now or datetime.now(timezone.utc),
        deadline=deadline,
        last_deadline=tender["last_deadline"],
        cancelled=bool(tender["cancelled"]),
        awarded=bool(tender["awarded"]),
        awarded_to=winners[0] if len(winners) == 1 else (f"{winners[0]} και άλλες" if winners else None),
        awarded_on=tender["awarded_on"],
        budget=budget,
        field_match=field_match,
        region_match=region_match,
        amount_min=profile["amount_min"] if profile else None,
        amount_max=profile["amount_max"] if profile else None,
        requirements=tuple(dict(requirement) for requirement in requirements),
    )
