"""Bid or skip for one tender and one workspace: load the facts, decide, store."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Iterable

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.domain.tables import tender_verdicts
from services.analytics import calibrations
from services.analytics.bid_signals import BidSignals, compute_bid_signals, procedure_category
from services.analytics.payment_record import buyer_payment_record
from services.analytics.payment_record import national as national_payments
from services.analytics.direct_award import likely_direct_award
from services.analytics.opportunity_scoring import profile_taxonomy_match_mode
from services.analytics.quality_gate import eligible_act_sql
from services.analytics.unit_prices import tender_unit_prices
from services.analytics.repeat_purchase import (
    LOOKBACK_DAYS,
    find_repeat,
    is_framework_call_off,
    load_earlier_contracts,
    repeat_odds,
)
from services.intelligence.requirement_reader import checklist_items

from .bid_cost import CostEstimate, MarginEstimate, estimate_cost, margin_from_accounts
from .what_changed import tender_changes
from .qualification import qualify
from .notices import scope_info, notice_order, access_checks
from . import tender_marks
from .verdict import STANDARD_VAT, TenderFacts, Verdict, decide, profile_fit

DIRECT_AWARD = "Απευθείας ανάθεση"

_PROFILE = sa.text(
    """
    SELECT cpv_prefixes, keywords, excluded_cpv_prefixes, excluded_keywords,
           nuts_codes, municipality, amount_min, amount_max, bid_cost, margin_pct, bid_day_rate,
           ARRAY(SELECT DISTINCT identifier.entity_id::TEXT FROM entity_identifiers identifier
                  WHERE identifier.scheme = 'AFM' AND identifier.value_normalized = profile.company_afm
                    AND identifier.is_current) AS own_ids,
           (SELECT feedback.label FROM opportunity_relevance_feedback feedback
             WHERE feedback.tenant_id = profile.tenant_id
               AND feedback.process_id = CAST(:process_id AS uuid)
               AND feedback.profile_version = profile.classification_version) AS feedback
    FROM business_profiles profile
    WHERE profile.tenant_id = CAST(:tenant_id AS uuid)
    """
)

_READING_SIZE = sa.text(
    """
    SELECT pages_total, jsonb_array_length(COALESCE(result->'requirements', '[]'::jsonb)) AS terms,
           result->>'participation_guarantee' AS guarantee
    FROM tender_requirement_readings
    WHERE tenant_id = CAST(:tenant_id AS uuid) AND process_id = CAST(:process_id AS uuid)
      AND status = 'READ' AND result IS NOT NULL
    """
)

_OWN_ACCOUNTS = sa.text(
    """
    SELECT fiscal_year, turnover, other_income, profit_before_tax
    FROM company_financials WHERE entity_id = ANY(CAST(:own_ids AS uuid[]))
    """
)


async def estimate_bid_economics(
    conn: AsyncConnection, *, profile: dict[str, Any], process_id: uuid.UUID, tenant_id: uuid.UUID,
    procedure: str | None, budget_net: Decimal | None, own_ids: Iterable[str], direct: bool = False,
) -> tuple[CostEstimate | None, MarginEstimate | None]:
    """The cost of an offer for this tender and what a contract leaves, for
    what the profile does not state. A request not yet announced whose amount
    makes a direct award the clear rule is costed as a direct award."""
    cost = margin = None
    if profile.get("bid_cost") is None:
        reading = (await conn.execute(_READING_SIZE, {
            "tenant_id": str(tenant_id), "process_id": str(process_id),
        })).mappings().first()
        cost = estimate_cost(
            procedure_category="DIRECT" if direct else procedure_category(procedure),
            budget_net=float(budget_net) if budget_net else None,
            pages_total=reading["pages_total"] if reading else None,
            terms=reading["terms"] if reading else None,
            guarantee_text=reading["guarantee"] if reading else None,
            day_rate=float(profile["bid_day_rate"]) if profile.get("bid_day_rate") else None,
        )
    if profile.get("margin_pct") is None:
        own = sorted(own_ids)
        years = (await conn.execute(_OWN_ACCOUNTS, {"own_ids": own})).mappings().all() if own else []
        margin = margin_from_accounts(years)
    return cost, margin


_TENDER = sa.text(
    f"""
    WITH act AS MATERIALIZED (
        SELECT a.id, a.act_type, a.submission_deadline, a.amount_net, a.procedure_type, a.submission_date,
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
        (SELECT process.buyer_entity_id FROM procurement_processes process
          WHERE process.id = CAST(:process_id AS uuid)) AS buyer_id,
        (SELECT ARRAY_AGG(DISTINCT code.cpv_code)
           FROM act JOIN act_cpv_codes code ON code.act_id = act.id) AS cpv_codes,
        (SELECT ARRAY_AGG(DISTINCT code.cpv_code)
           FROM act JOIN act_cpv_codes code ON code.act_id = act.id AND code.is_primary) AS main_cpv_codes,
        (SELECT ARRAY_AGG(DISTINCT place.nuts_code) FILTER (WHERE place.nuts_code IS NOT NULL)
           FROM act JOIN act_locations place ON place.act_id = act.id) AS nuts_codes,
        (SELECT ARRAY_REMOVE(ARRAY_AGG(DISTINCT COALESCE(
                    place.municipality_name, place.place_text, place.regional_unit_name, place.region_name)), NULL)
           FROM act JOIN act_locations place ON place.act_id = act.id) AS location_names,
        (SELECT MAX(act.submission_deadline) FROM act
          WHERE act.act_type IN ('REQUEST', 'APPROVED_REQUEST', 'NOTICE')) AS last_deadline,
        -- The published date, as the direct-award numbers were measured from it.
        (SELECT MIN(COALESCE(act.submission_date, act.happened_on)) FROM act
          WHERE act.act_type = 'REQUEST') AS requested_on,
        (SELECT act.amount_net FROM act
          WHERE act.act_type IN ('NOTICE', 'REQUEST') AND act.amount_net > 0
          ORDER BY (act.act_type = 'NOTICE') DESC, act.happened_on DESC NULLS LAST, act.id LIMIT 1) AS budget_net,
        (SELECT act.procedure_type FROM act
          WHERE act.act_type = 'NOTICE' AND act.procedure_type IS NOT NULL
          ORDER BY act.happened_on DESC NULLS LAST, act.id LIMIT 1) AS procedure_type,
        EXISTS (SELECT 1 FROM completed) AS awarded,
        EXISTS (SELECT 1 FROM act WHERE act.act_type IN ('NOTICE', 'TED_NOTICE')) AS announced,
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


# The company's earlier awards and contracts from this buyer, other than this one.
_KNOWN_TO_BUYER = sa.text(
    f"""
    SELECT COUNT(DISTINCT a.process_id) AS awards, MAX(a.submission_date) AS last_on
    FROM act_parties party
    JOIN procurement_acts a ON a.id = party.act_id
    JOIN procurement_processes process ON process.id = a.process_id
    WHERE party.entity_id = ANY(CAST(:own_ids AS UUID[])) AND party.party_role IN ('SUPPLIER', 'CONTRACTOR')
      AND a.act_type IN ('AWARD', 'CONTRACT') AND {eligible_act_sql("a")}
      AND process.buyer_entity_id = CAST(:buyer_id AS UUID) AND a.process_id <> CAST(:process_id AS UUID)
      AND a.submission_date <= CAST(:today AS DATE)
    """
)


async def _repeat_purchase(
    conn: AsyncConnection, *, process_id: uuid.UUID, title: str | None, buyer_id: Any, before: Any,
    main_cpv_codes: list[str], own_ids: frozenset[str],
) -> dict[str, Any] | None:
    earlier = await load_earlier_contracts(
        conn, [buyer_id], since=before - timedelta(days=LOOKBACK_DAYS), until=before,
    )
    found = find_repeat(title, earlier.get(str(buyer_id), ()), before=before, process_id=str(process_id))
    if found is None:
        return None
    division = min((code[:2] for code in main_cpv_codes), default=None)
    odds = repeat_odds(division) or {}
    return {
        "signed_on": found.signed_on, "title": found.title, "supplier_names": list(found.supplier_names),
        "yours": bool(own_ids & set(found.supplier_ids)), "similarity": found.similarity,
        "new_supplier_pct": odds.get("new_supplier_pct"), "same_supplier_pct": odds.get("same_supplier_pct"),
        "cases": odds.get("cases"), "scope": odds.get("scope"),
    }


def _lot_sentence(plan: Any) -> str | None:
    """Which lots the company can bid for, when some combination is covered."""
    if plan is None or not any(combo.status == "MET" for combo in plan.combinations):
        return None
    return plan.sentence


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
    await calibrations.refresh_if_stale(conn)
    params = {"process_id": str(process_id), "tenant_id": str(tenant_id)}
    row = (await conn.execute(_PROFILE, params)).mappings().first()
    profile = dict(row) if row is not None else None
    if profile is not None:
        profile["taxonomy_match_mode"] = profile_taxonomy_match_mode(
            profile["cpv_prefixes"] or [], profile["keywords"] or [],
        )
    tender = (await conn.execute(_TENDER, {"process_id": str(process_id)})).mappings().one()
    field_match, region_match = profile_fit(
        profile, title=title, cpv_codes=tender["cpv_codes"] or (),
        main_cpv_codes=tender["main_cpv_codes"] or (), nuts_codes=tender["nuts_codes"] or (),
        location_names=tender["location_names"] or (),
    )
    if profile is not None and profile["feedback"] == "RELEVANT":
        field_match = True  # the owner said so; that outranks the CPV codes
    winners = [" ".join(str(name).replace(",", " ").split()) for name in tender["winners"] or ()]
    announced = bool(tender["announced"])
    now = now or datetime.now(timezone.utc)
    today = now.date()
    direct_award = None if announced else likely_direct_award(tender["budget_net"])
    own_ids = frozenset(profile["own_ids"] or ()) if profile else frozenset()
    buyer_id = tender["buyer_id"]

    known_to_buyer = None
    if own_ids and buyer_id is not None:
        known = (await conn.execute(_KNOWN_TO_BUYER, {
            "own_ids": sorted(own_ids), "buyer_id": str(buyer_id), "process_id": str(process_id), "today": today,
        })).mappings().one()
        if known["awards"]:
            known_to_buyer = {"awards": int(known["awards"]), "last_on": known["last_on"]}

    # Only a direct award, or a request that is not announced, can be a
    # call-off or a repeat that the earlier supplier keeps.
    direct = direct_award is not None or procedure_category(tender["procedure_type"]) == "DIRECT"
    call_off = (direct or not announced) and is_framework_call_off(title)
    repeat = None
    if direct and not call_off and buyer_id is not None:
        repeat = await _repeat_purchase(
            conn, process_id=process_id, title=title, buyer_id=buyer_id,
            before=tender["requested_on"] or today, main_cpv_codes=list(tender["main_cpv_codes"] or ()),
            own_ids=own_ids,
        )
    cost_estimate = margin_estimate = None
    if profile is not None:
        cost_estimate, margin_estimate = await estimate_bid_economics(
            conn, profile=profile, process_id=process_id, tenant_id=tenant_id,
            procedure=tender["procedure_type"], budget_net=tender["budget_net"] or (
                budget / Decimal(str(1 + STANDARD_VAT)) if budget else None),
            own_ids=own_ids, direct=direct,
        )
    return TenderFacts(
        now=now,
        deadline=deadline,
        last_deadline=tender["last_deadline"],
        cancelled=bool(tender["cancelled"]),
        announced=announced,
        awarded=bool(tender["awarded"]),
        awarded_to=winners[0] if len(winners) == 1 else (f"{winners[0]} και άλλες" if winners else None),
        awarded_on=tender["awarded_on"],
        budget=budget,
        field_match=field_match,
        region_match=region_match,
        amount_min=profile["amount_min"] if profile else None,
        amount_max=profile["amount_max"] if profile else None,
        requirements=tuple(dict(requirement) for requirement in requirements),
        lots=_lot_sentence(getattr(requirements, "lot_plan", None)),
        budget_net=tender["budget_net"],
        procedure=tender["procedure_type"],
        requested_on=tender["requested_on"],
        direct_award=direct_award,
        bid_cost=profile["bid_cost"] if profile else None,
        margin_pct=profile["margin_pct"] if profile else None,
        cost_estimate=cost_estimate,
        margin_estimate=margin_estimate,
        unit_prices=await tender_unit_prices(conn, process_id),
        own_supplier_ids=own_ids,
        known_to_buyer=known_to_buyer,
        call_off=call_off,
        repeat=repeat,
        changes=tuple(found.changes) if (found := await tender_changes(conn, process_id, today=today)) else (),
        payment_record=await buyer_payment_record(conn, buyer_id, today=today) if buyer_id is not None else None,
        country_payments=national_payments(),
    )


async def load_tender(conn: AsyncConnection, *, process_id: uuid.UUID, tenant_id: uuid.UUID) -> Any | None:
    """The tender as its latest notice describes it, with this workspace's score."""
    return (
        await conn.execute(
            sa.text(
                f"""
                WITH representative AS (
                    SELECT
                        act.id,
                        COALESCE(act.amount_gross, act.amount_net) AS amount,
                        act.amount_net,
                        act.submission_deadline AS deadline
                    FROM procurement_acts act
                    WHERE act.process_id = CAST(:process_id AS UUID)
                      AND {eligible_act_sql("act")}
                    ORDER BY {notice_order("act")}
                    LIMIT 1
                ),
                profile AS (
                    SELECT classification_version
                    FROM business_profiles
                    WHERE tenant_id = CAST(:tenant_id AS UUID)
                )
                SELECT
                    process.id,
                    process.public_id,
                    process.title,
                    process.currency,
                    buyer.canonical_name AS buyer_name,
                    COALESCE(
                        process.estimated_value,
                        process.current_contract_value,
                        representative.amount
                    ) AS budget,
                    -- Before VAT, as the tender page shows it.
                    representative.amount_net AS budget_net,
                    representative.deadline, representative.id AS notice_id,
                    COALESCE(score.total_score, 50) AS opportunity_score,
                    COALESCE(score.data_confidence_score, 35) AS data_confidence,
                    COALESCE(score.cpv_company_fit_score, 0) AS cpv_fit,
                    COALESCE(score.buyer_affinity_score, 0) AS buyer_fit,
                    COALESCE(score.timing_score, 0) AS timing_fit,
                    COALESCE(score.competitive_attractiveness_score, 0) AS competition_fit,
                    COALESCE(score.contract_value_fit_score, 0) AS value_fit
                FROM procurement_processes process
                LEFT JOIN representative ON TRUE
                LEFT JOIN entities buyer ON buyer.id = process.buyer_entity_id
                LEFT JOIN profile ON TRUE
                LEFT JOIN opportunity_scores score
                  ON score.process_id = process.id
                 AND score.tenant_id = CAST(:tenant_id AS UUID)
                 AND score.profile_version = profile.classification_version
                WHERE process.id = CAST(:process_id AS UUID)
                """
            ),
            {"process_id": str(process_id), "tenant_id": str(tenant_id)},
        )
    ).mappings().first()


async def _base_requirements(
    conn: AsyncConnection, *, process_id: uuid.UUID, tenant_id: uuid.UUID,
) -> list[dict[str, Any]]:
    """The workspace's checklist; else the terms the AI model read in the
    documents; else the unreviewed fields found by word matching."""
    requirement_rows = (
        await conn.execute(
            sa.text(
                """
                SELECT
                    requirement.id, requirement.updated_at,
                    requirement.requirement_type,
                    requirement.title,
                    requirement.description,
                    requirement.status,
                    requirement.mandatory,
                    requirement.evidence_document_id,
                    requirement.evidence_page,
                    requirement.source_excerpt,
                    EXISTS (
                        SELECT 1
                        FROM bid_certificate_links link
                        WHERE link.requirement_id = requirement.id
                    ) AS has_certificate
                FROM bid_workspaces workspace
                JOIN bid_requirements requirement
                  ON requirement.bid_workspace_id = workspace.id
                WHERE workspace.tenant_id = CAST(:tenant_id AS UUID)
                  AND workspace.process_id = CAST(:process_id AS UUID)
                ORDER BY requirement.mandatory DESC, requirement.requirement_type, requirement.title
                """
            ),
            {"tenant_id": str(tenant_id), "process_id": str(process_id)},
        )
    ).mappings().all()
    reading = (
        await conn.execute(
            sa.text(
                """
                SELECT result FROM tender_requirement_readings
                WHERE tenant_id = CAST(:tenant_id AS UUID) AND process_id = CAST(:process_id AS UUID)
                  AND status = 'READ' AND result IS NOT NULL
                """
            ),
            {"tenant_id": str(tenant_id), "process_id": str(process_id)},
        )
    ).scalar()
    if reading:
        # A partial manual checklist must not hide terms from the reading.
        rows = [dict(r) for r in requirement_rows]
        indexed = {(r["title"],str(r["evidence_document_id"]),r["evidence_page"]): r for r in rows}
        for item in checklist_items(reading):
            manual = indexed.get((item["title"],str(item["evidence_document_id"]),item["evidence_page"]))
            if manual is None:
                rows.append(item)
            else:
                manual["mandatory"] = True
                manual["kind"]=item.get("kind")
                manual["reserved_to"] = item.get("reserved_to")
                # The same term: it follows the lots chosen the way the reading says.
                for name in ("lots", "lot_rule", "lot_amounts"):
                    manual[name] = item.get(name)
        if rows:
            return rows
    if not requirement_rows:
        requirement_rows = (
            await conn.execute(
                sa.text(
                    """
                    SELECT
                        field.id,
                        CASE
                            WHEN field.category ILIKE '%cert%' THEN 'CERTIFICATE'
                            WHEN field.category ILIKE '%technic%' THEN 'TECHNICAL'
                            WHEN field.category ILIKE '%financ%' THEN 'FINANCIAL'
                            ELSE 'OTHER'
                        END AS requirement_type,
                        field.field_name AS title,
                        field.value::TEXT AS description,
                        'UNREVIEWED' AS status,
                        TRUE AS mandatory,
                        field.document_id AS evidence_document_id,
                        field.page_number AS evidence_page,
                        field.source_excerpt,
                        FALSE AS has_certificate
                    FROM document_compliance_fields field
                    WHERE field.process_id = CAST(:process_id AS UUID)
                    ORDER BY field.confidence DESC, field.category, field.field_name
                    LIMIT 50
                    """
                ),
                {"process_id": str(process_id)},
            )
        ).mappings().all()

    return [dict(row) for row in requirement_rows]


async def load_requirements(
    conn: AsyncConnection,
    *,
    process_id: uuid.UUID,
    tenant_id: uuid.UUID,
    lot: str = "ALL",
) -> list[dict[str, Any]]:
    terms = await _base_requirements(conn, process_id=process_id, tenant_id=tenant_id)
    if terms:
        info = await scope_info(conn, dict(process=process_id, lot=lot))
        for t in terms:
            t["notice_version"] = info["version"]
    return await qualify(conn, terms, tenant_id, process_id, lot)


async def decide_tender(
    conn: AsyncConnection,
    *,
    tender: Any,
    requirements: list[dict[str, Any]],
    process_id: uuid.UUID,
    tenant_id: uuid.UUID,
    plan: dict[str, Any] | None = None,
    lot: str = "ALL",
) -> tuple[Verdict, BidSignals | None]:
    facts = await load_tender_facts(
        conn,
        process_id=process_id,
        tenant_id=tenant_id,
        title=tender["title"],
        budget=tender["budget"],
        deadline=tender["deadline"],
        requirements=requirements,
    )
    from services.analytics.bid_scenarios import concerns
    from .bid_journal import latest

    commercial = []
    key = dict(process=process_id, lot=lot, tenant=tenant_id)
    key["afm"] = (
        await conn.execute(
            sa.text("SELECT company_afm FROM business_profiles WHERE tenant_id=:tenant"), key,
        )
    ).scalar()
    info = None
    if key["afm"]:
        # The owner's answers: invited or not (also on a request that is not
        # announced yet), and an override of a Skip on the odds.
        info = await scope_info(conn, key)
        override = await tender_marks.active_override(conn, key)
        facts = replace(
            facts, access=await access_checks(conn, key, info["version"]),
            override=override["reason"] if override else None,
        )
    if facts.announced or lot != "ALL":
        info = info or await scope_info(conn, key)
        access = facts.access
        journal = (
            (
                await conn.execute(
                    sa.text("""
            SELECT seq,kind,payload FROM bid_journal WHERE tenant_id=:tenant AND company_afm=:afm
            AND process_id=:process AND lot=:lot ORDER BY seq
        """),
                    key,
                )
            )
            .mappings()
            .all()
            if key["afm"]
            else []
        )
        plan = plan or latest(journal, "SCENARIO")
        if plan or info["notice"] or any(t.get("partner_id") for t in requirements):
            commercial = concerns(
                plan,
                journal,
                requirements,
                plan.get("forecast") if plan else None,
                info["version"],
                access,
            )
        if latest(journal, "SUBMISSION"):
            commercial.append("Η υποβολή έχει ήδη καταγραφεί.")
        if info["files"]:
            assigned = {
                r["payload"]["target"]: r["payload"]["status"]
                for r in journal
                if r["kind"] == "BINDING" and r["payload"]["version"] == info["version"]
            }
            if any(
                assigned.get(str(f["id"])) not in ("INCLUDE", "EXCLUDE")
                for f in info["files"]
            ):
                commercial.append("Ελέγξτε τα συνημμένα της διακήρυξης.")
        facts = replace(
            facts,
            access=access,
            scope_issues=tuple(info["issues"]),
            awarded=info["closed"] if lot != "ALL" or info["lots"] else facts.awarded,
            awarded_to=None if lot != "ALL" else facts.awarded_to,
            awarded_on=None if lot != "ALL" else facts.awarded_on,
            procedure=info["procedure"] or facts.procedure,
            cancelled=info["cancelled"] or facts.cancelled,
            call_off=facts.call_off
            or info["agreement"] == "CALL_OFF"
            or is_framework_call_off(tender["title"] or ""),
        )
    if plan:
        # The company's actual price scenario replaces estimated margin and
        # discount. Never discount the proposed price a second time.
        facts = replace(
            facts,
            budget=Decimal(plan["budget_net"]),
            budget_net=Decimal(plan["budget_net"]),
            cost_estimate=None,
            margin_estimate=None,
            bid_cost=None,
            margin_pct=None,
        )
    # A request that will most likely become a direct award is compared with
    # direct awards, not with tenders.
    signals = await compute_bid_signals(
        conn,
        process_id,
        procedure_hint=DIRECT_AWARD if facts.direct_award else None,
    )
    advice = decide(facts, signals)
    if advice.verdict == "GO_WITH_PARTNER" and (
        advice.decided_by == "PARTNER_FOR_GAP" or not (plan and plan.get("partner_id"))
    ):
        commercial.append(advice.headline)
    if commercial and advice.verdict in ("GO", "GO_WITH_PARTNER"):
        advice = replace(
            advice,
            verdict="CONSIDER",
            headline=" ".join(commercial),
            decided_by="COMMERCIAL_REVIEW",
            certainty="LOW",
        )
    return advice, signals


# More open matches than anyone reads in a day; the best-scored ones come first.
MAX_STORED_VERDICTS = 300


async def refresh_verdicts(conn: AsyncConnection, tenant_id: uuid.UUID, *, limit: int = MAX_STORED_VERDICTS) -> int:
    """Store bid-or-skip for the workspace's scored tenders. Commits at the end."""
    process_ids = (await conn.execute(sa.text(
        """
        SELECT score.process_id FROM opportunity_scores score
        WHERE score.tenant_id = :tenant_id
          AND score.profile_version = COALESCE((
              SELECT profile.classification_version FROM business_profiles profile
              WHERE profile.tenant_id = :tenant_id), 1)
        ORDER BY score.total_score DESC, score.process_id
        LIMIT :limit
        """
    ), {"tenant_id": tenant_id, "limit": limit})).scalars().all()
    rows = []
    for process_id in process_ids:
        tender = await load_tender(conn, process_id=process_id, tenant_id=tenant_id)
        if tender is None:
            continue
        requirements = await load_requirements(conn, process_id=process_id, tenant_id=tenant_id)
        verdict, _ = await decide_tender(
            conn, tender=tender, requirements=requirements, process_id=process_id, tenant_id=tenant_id,
        )
        rows.append(_stored(tenant_id, process_id, verdict))
    await conn.execute(tender_verdicts.delete().where(tender_verdicts.c.tenant_id == tenant_id))
    if rows:
        await conn.execute(tender_verdicts.insert(), rows)
    await conn.commit()
    return len(rows)


def _stored(tenant_id: uuid.UUID, process_id: uuid.UUID, verdict: Verdict) -> dict[str, Any]:
    return {
        "tenant_id": tenant_id, "process_id": process_id, "verdict": verdict.verdict,
        "headline": verdict.headline, "decided_by": verdict.decided_by, "certainty": verdict.certainty,
        "asks_invitation": verdict.asks_invitation, "invitation": verdict.invitation,
    }


async def store_verdict(conn: AsyncConnection, tenant_id: uuid.UUID, process_id: uuid.UUID) -> Verdict | None:
    """Decide one tender again and keep the answer for the list, after the
    owner said something about it. Does not commit."""
    tender = await load_tender(conn, process_id=process_id, tenant_id=tenant_id)
    if tender is None:
        return None
    requirements = await load_requirements(conn, process_id=process_id, tenant_id=tenant_id)
    verdict, _ = await decide_tender(
        conn, tender=tender, requirements=requirements, process_id=process_id, tenant_id=tenant_id,
    )
    await conn.execute(tender_verdicts.delete().where(
        tender_verdicts.c.tenant_id == tenant_id, tender_verdicts.c.process_id == process_id,
    ))
    await conn.execute(tender_verdicts.insert().values(**_stored(tenant_id, process_id, verdict)))
    return verdict
