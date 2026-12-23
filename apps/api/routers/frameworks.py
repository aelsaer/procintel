"""Framework agreement and route-to-market intelligence."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection
from services.search_index.lexical import query_concept_pattern, taxonomy_cpv_patterns

from packages.auth.jwt_verifier import AuthenticatedUser
from packages.domain.tables import (
    act_cpv_codes,
    act_identifiers,
    act_locations,
    act_parties,
    alert_rules,
    alert_delivery_targets,
    entities,
    framework_supplier_memberships,
    framework_watches,
    procurement_acts,
    procurement_processes,
)
from services.intelligence.frameworks import (
    framework_relevance_score,
    framework_window_status,
)
from services.intelligence.tender_brief import links_for_display_identifier

from ..auth import get_current_user, require_role
from ..db import get_tenant_scoped_conn
from ..queries import parse_uuid_or_422
from ..workspace import ensure_workspace_user, tenant_uuid

router = APIRouter(prefix="/v1/frameworks", tags=["frameworks"])
_EDIT_ROLES = ("OWNER", "ADMIN", "ANALYST", "SALES", "BID_MANAGER")


class FrameworkSupplierResponse(BaseModel):
    entity_id: str
    name: str
    lot_identifier: str | None
    awarded_value: Decimal | None
    membership_status: str


class FrameworkResponse(BaseModel):
    act_id: str
    process_id: str | None
    public_id: str | None
    title: str
    buyer_id: str | None
    buyer_name: str | None
    cpv_codes: list[str]
    status: str
    publication_date: date | None
    valid_from: date | None
    valid_until: date | None
    days_to_expiry: int | None
    ceiling_amount: Decimal | None
    realized_spend: Decimal
    utilization: float | None
    call_off_count: int
    suppliers: list[FrameworkSupplierResponse]
    buyer_count: int
    relevance_score: float
    official_identifier: str | None
    official_url: str | None
    watched: bool
    watch_id: str | None
    notify_before_days: int | None


class FrameworkListResponse(BaseModel):
    generated_at: datetime
    summary: dict[str, int | float | str | None]
    frameworks: list[FrameworkResponse]
    methodology: list[str]


class FrameworkWatchRequest(BaseModel):
    notify_before_days: int = Field(default=90, ge=7, le=730)
    email_notifications: bool = False


def _csv_values(value: str | None) -> list[str]:
    return list(dict.fromkeys(item.strip() for item in (value or "").split(",") if item.strip()))


async def _framework_details(
    conn: AsyncConnection,
    rows: list,
) -> tuple[
    dict[uuid.UUID, list[str]],
    dict[uuid.UUID, list[FrameworkSupplierResponse]],
    dict[uuid.UUID, tuple[int, Decimal, int]],
    dict[uuid.UUID, tuple[str, str]],
]:
    framework_ids = [row.id for row in rows]
    process_to_frameworks: dict[uuid.UUID, list[uuid.UUID]] = {}
    for row in rows:
        if row.process_id is not None:
            process_to_frameworks.setdefault(row.process_id, []).append(row.id)
    standalone = {row.id for row in rows if row.process_id is None}
    cpvs: dict[uuid.UUID, set[str]] = {act_id: set() for act_id in framework_ids}
    cpv_scope_act = procurement_acts.alias("framework_cpv_act")
    cpv_rows = (
        await conn.execute(
            sa.select(
                cpv_scope_act.c.id,
                cpv_scope_act.c.process_id,
                act_cpv_codes.c.cpv_code,
            )
            .join(act_cpv_codes, act_cpv_codes.c.act_id == cpv_scope_act.c.id)
            .where(
                cpv_scope_act.c.is_current.is_(True),
                sa.or_(
                    cpv_scope_act.c.process_id.in_(list(process_to_frameworks)),
                    cpv_scope_act.c.id.in_(standalone),
                ),
            )
        )
    ).all()
    for cpv_row in cpv_rows:
        framework_targets = process_to_frameworks.get(
            cpv_row.process_id, [cpv_row.id]
        )
        for framework_id in framework_targets:
            if framework_id in cpvs:
                cpvs[framework_id].add(cpv_row.cpv_code)

    membership_rows = (
        await conn.execute(
            sa.select(
                framework_supplier_memberships.c.framework_act_id,
                framework_supplier_memberships.c.supplier_entity_id,
                entities.c.canonical_name,
                framework_supplier_memberships.c.lot_identifier,
                framework_supplier_memberships.c.awarded_value,
                framework_supplier_memberships.c.membership_status,
            )
            .join(entities, entities.c.id == framework_supplier_memberships.c.supplier_entity_id)
            .where(framework_supplier_memberships.c.framework_act_id.in_(framework_ids))
        )
    ).all()
    suppliers: dict[
        uuid.UUID,
        dict[tuple[uuid.UUID, str | None], FrameworkSupplierResponse],
    ] = {act_id: {} for act_id in framework_ids}
    for supplier_row in membership_rows:
        suppliers[supplier_row.framework_act_id][
            (supplier_row.supplier_entity_id, supplier_row.lot_identifier)
        ] = FrameworkSupplierResponse(
            entity_id=str(supplier_row.supplier_entity_id),
            name=supplier_row.canonical_name,
            lot_identifier=supplier_row.lot_identifier,
            awarded_value=supplier_row.awarded_value,
            membership_status=supplier_row.membership_status,
        )
    direct_rows = (
        await conn.execute(
            sa.select(
                act_parties.c.act_id,
                act_parties.c.entity_id,
                entities.c.canonical_name,
                act_parties.c.lot_id,
                act_parties.c.amount,
            )
            .join(entities, entities.c.id == act_parties.c.entity_id)
            .where(
                act_parties.c.act_id.in_(framework_ids),
                act_parties.c.party_role.in_(("SUPPLIER", "CONTRACTOR", "CONSORTIUM_MEMBER")),
            )
        )
    ).all()
    for row in direct_rows:
        lot = str(row.lot_id) if row.lot_id else None
        suppliers[row.act_id].setdefault(
            (row.entity_id, lot),
            FrameworkSupplierResponse(
                entity_id=str(row.entity_id),
                name=row.canonical_name,
                lot_identifier=lot,
                awarded_value=row.amount,
                membership_status="PUBLISHED",
            ),
        )
    supplier_lists = {
        act_id: sorted(items.values(), key=lambda item: item.name)
        for act_id, items in suppliers.items()
    }

    call_off_rows = (
        await conn.execute(
            sa.text(
                """
                WITH candidates AS (
                    SELECT
                        CASE WHEN link.from_act_id = ANY(CAST(:framework_ids AS UUID[]))
                             THEN link.from_act_id ELSE link.to_act_id END AS framework_id,
                        CASE WHEN link.from_act_id = ANY(CAST(:framework_ids AS UUID[]))
                             THEN link.to_act_id ELSE link.from_act_id END AS call_off_id
                    FROM act_links link
                    WHERE (link.from_act_id = ANY(CAST(:framework_ids AS UUID[]))
                           OR link.to_act_id = ANY(CAST(:framework_ids AS UUID[])))
                      AND link.link_type IN ('EXECUTES', 'RELATED_TO', 'AWARDS')
                ), call_offs AS (
                    SELECT DISTINCT candidates.framework_id, act.id,
                           COALESCE(act.amount_net, act.amount_gross, 0) AS amount
                    FROM candidates
                    JOIN procurement_acts act ON act.id = candidates.call_off_id
                    WHERE act.is_current = TRUE
                      AND act.agreement_type = 'CALL_OFF'
                      AND act.id <> candidates.framework_id
                ), metrics AS (
                    SELECT framework_id, COUNT(*) AS call_off_count,
                           COALESCE(SUM(amount), 0) AS realized_spend
                    FROM call_offs GROUP BY framework_id
                ), buyers AS (
                    SELECT call_offs.framework_id,
                           COUNT(DISTINCT party.entity_id) AS buyer_count
                    FROM call_offs
                    JOIN act_parties party ON party.act_id = call_offs.id
                    WHERE party.party_role IN ('BUYER', 'CONTRACTING_AUTHORITY')
                    GROUP BY call_offs.framework_id
                )
                SELECT metrics.framework_id, metrics.call_off_count,
                       metrics.realized_spend, COALESCE(buyers.buyer_count, 0) AS buyer_count
                FROM metrics LEFT JOIN buyers USING (framework_id)
                """
            ),
            {
                "framework_ids": framework_ids,
            },
        )
    ).all()
    call_offs = {
        row.framework_id: (
            int(row.call_off_count),
            Decimal(row.realized_spend or 0),
            int(row.buyer_count),
        )
        for row in call_off_rows
    }

    identifier_rows = (
        await conn.execute(
            sa.select(
                act_identifiers.c.act_id,
                act_identifiers.c.scheme,
                act_identifiers.c.value_raw,
            )
            .where(
                act_identifiers.c.act_id.in_(framework_ids),
                act_identifiers.c.scheme.in_(("ADAM", "ADA", "TED_NOTICE_ID")),
            )
            .order_by(
                act_identifiers.c.act_id,
                sa.case(
                    (act_identifiers.c.scheme == "ADAM", 1),
                    (act_identifiers.c.scheme == "ADA", 2),
                    else_=3,
                ),
            )
        )
    ).all()
    identifiers: dict[uuid.UUID, tuple[str, str]] = {}
    for identifier_row in identifier_rows:
        identifiers.setdefault(
            identifier_row.act_id,
            (identifier_row.scheme, identifier_row.value_raw),
        )
    return (
        {act_id: sorted(values) for act_id, values in cpvs.items()},
        supplier_lists,
        call_offs,
        identifiers,
    )


@router.get("", response_model=FrameworkListResponse)
async def list_frameworks(
    cpv_prefixes: str | None = Query(default=None),
    keywords: str | None = Query(default=None),
    taxonomy_match: str | None = Query(default=None, max_length=32),
    excluded_cpv_prefixes: str | None = Query(default=None),
    excluded_keywords: str | None = Query(default=None),
    nuts_code: str | None = Query(default=None),
    municipality: str | None = Query(default=None),
    amount_min: Decimal | None = Query(default=None, ge=0),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    limit: int = Query(default=60, ge=1, le=200),
    user: AuthenticatedUser = Depends(get_current_user),
    conn: AsyncConnection = Depends(get_tenant_scoped_conn),
) -> FrameworkListResponse:
    cpvs = _csv_values(cpv_prefixes)
    excluded_cpvs = _csv_values(excluded_cpv_prefixes)
    terms = _csv_values(keywords)
    excluded_terms = _csv_values(excluded_keywords)
    keyword_patterns = [
        pattern
        for value in terms
        if (pattern := query_concept_pattern(value)) is not None
    ]
    match_mode = str(taxonomy_match or "ANY").upper()
    cpv_likes = taxonomy_cpv_patterns(
        cpvs,
        match_mode=match_mode,
        has_keywords=bool(keyword_patterns),
    )
    excluded_keyword_patterns = [
        pattern
        for value in excluded_terms
        if (pattern := query_concept_pattern(value)) is not None
    ]
    buyer = entities.alias("framework_buyer")
    scope_act = procurement_acts.alias("framework_scope_act")
    scope_location = act_locations.alias("framework_scope_location")
    same_process = sa.or_(
        sa.and_(
            procurement_acts.c.process_id.is_not(None),
            scope_act.c.process_id == procurement_acts.c.process_id,
        ),
        scope_act.c.id == procurement_acts.c.id,
    )
    query = (
        sa.select(
            procurement_acts,
            procurement_processes.c.public_id,
            procurement_processes.c.title.label("process_title"),
            procurement_processes.c.buyer_entity_id,
            buyer.c.canonical_name.label("buyer_name"),
            framework_watches.c.id.label("watch_id"),
            framework_watches.c.notify_before_days,
        )
        .outerjoin(procurement_processes, procurement_processes.c.id == procurement_acts.c.process_id)
        .outerjoin(buyer, buyer.c.id == procurement_processes.c.buyer_entity_id)
        .outerjoin(
            framework_watches,
            sa.and_(
                framework_watches.c.framework_act_id == procurement_acts.c.id,
                framework_watches.c.tenant_id == tenant_uuid(user),
            ),
        )
        .where(
            procurement_acts.c.agreement_type == "FRAMEWORK_AGREEMENT",
            procurement_acts.c.is_current.is_(True),
            procurement_acts.c.act_type != "PAYMENT",
        )
    )
    if cpv_likes or keyword_patterns:
        query = query.where(
            sa.exists(
                sa.select(1).select_from(scope_act).where(
                    same_process,
                    scope_act.c.is_current.is_(True),
                    sa.func.procintel_taxonomy_match(
                        scope_act.c.id,
                        sa.func.coalesce(
                            scope_act.c.title,
                            procurement_processes.c.title,
                            "",
                        ),
                        sa.cast(cpv_likes, sa.ARRAY(sa.Text)),
                        sa.cast(keyword_patterns, sa.ARRAY(sa.Text)),
                        match_mode in {"ALL", "CPV_AND_KEYWORD"},
                    ),
                )
            )
        )
    if excluded_cpvs:
        query = query.where(
            ~sa.exists(
                sa.select(1).select_from(
                    scope_act.join(act_cpv_codes, act_cpv_codes.c.act_id == scope_act.c.id)
                ).where(
                    same_process,
                    scope_act.c.is_current.is_(True),
                    sa.or_(*(act_cpv_codes.c.cpv_code.like(f"{prefix}%") for prefix in excluded_cpvs)),
                )
            )
        )
    if excluded_keyword_patterns:
        query = query.where(
            ~sa.exists(
                sa.select(1).select_from(scope_act).where(
                    same_process,
                    scope_act.c.is_current.is_(True),
                    sa.func.procintel_taxonomy_match(
                        scope_act.c.id,
                        sa.func.coalesce(
                            scope_act.c.title,
                            procurement_processes.c.title,
                            "",
                        ),
                        sa.cast([], sa.ARRAY(sa.Text)),
                        sa.cast(excluded_keyword_patterns, sa.ARRAY(sa.Text)),
                        False,
                    ),
                )
            )
        )
    if nuts_code:
        query = query.where(
            sa.exists(
                sa.select(1).select_from(
                    scope_act.join(scope_location, scope_location.c.act_id == scope_act.c.id)
                ).where(
                    same_process,
                    scope_act.c.is_current.is_(True),
                    sa.func.upper(scope_location.c.nuts_code).like(f"{nuts_code.upper()}%"),
                )
            )
        )
    if municipality and municipality.strip():
        municipality_like = f"%{municipality.strip()}%"
        query = query.where(
            sa.exists(
                sa.select(1).select_from(
                    scope_act.join(scope_location, scope_location.c.act_id == scope_act.c.id)
                ).where(
                    same_process,
                    scope_act.c.is_current.is_(True),
                    sa.or_(
                        scope_location.c.municipality_name.ilike(municipality_like),
                        scope_location.c.place_text.ilike(municipality_like),
                        scope_location.c.regional_unit_name.ilike(municipality_like),
                    ),
                )
            )
        )
    if amount_min is not None:
        query = query.where(
            sa.func.coalesce(
                procurement_acts.c.framework_ceiling_amount,
                procurement_acts.c.amount_gross,
                procurement_acts.c.amount_net,
                procurement_processes.c.estimated_value,
                procurement_processes.c.awarded_value,
                0,
            ) >= amount_min
        )
    # A framework belongs in a selected period when its validity overlaps it;
    # publication date is only the fallback start when no explicit start exists.
    if date_from:
        query = query.where(
            sa.or_(
                procurement_acts.c.end_date.is_(None),
                procurement_acts.c.end_date >= date_from,
            )
        )
    if date_to:
        effective_start = sa.func.coalesce(
            procurement_acts.c.start_date,
            procurement_acts.c.publication_date,
        )
        query = query.where(
            sa.or_(effective_start.is_(None), effective_start <= date_to)
        )

    rows = (
        await conn.execute(
            query.order_by(
                sa.case(
                    (procurement_acts.c.end_date < sa.func.current_date(), 4),
                    (
                        procurement_acts.c.end_date
                        <= sa.func.current_date() + sa.text("INTERVAL '180 days'"),
                        1,
                    ),
                    (procurement_acts.c.end_date.is_not(None), 2),
                    else_=3,
                ),
                procurement_acts.c.end_date.asc().nulls_last(),
                sa.case(
                    (procurement_acts.c.act_type == "CONTRACT", 1),
                    (procurement_acts.c.act_type == "AWARD", 2),
                    (procurement_acts.c.act_type == "NOTICE", 3),
                    else_=4,
                ),
                procurement_acts.c.publication_date.desc().nulls_last(),
            ).limit(limit)
        )
    ).all()
    selected_rows = rows[:limit]

    if selected_rows:
        cpv_map, supplier_map, call_off_map, identifier_map = await _framework_details(
            conn, selected_rows
        )
    else:
        cpv_map, supplier_map, call_off_map, identifier_map = {}, {}, {}, {}
    results: list[FrameworkResponse] = []
    today = datetime.now(timezone.utc).date()
    for row in selected_rows:
        cpv_codes = cpv_map.get(row.id, [])
        suppliers = supplier_map.get(row.id, [])
        call_off_count, realized_spend, buyer_count = call_off_map.get(
            row.id, (0, Decimal(0), 0)
        )
        identifier = identifier_map.get(row.id)
        official_url = None
        official_identifier = None
        if identifier:
            scheme, official_identifier = identifier
            official_url, _ = links_for_display_identifier(scheme, official_identifier)
        status = framework_window_status(row.end_date, today=today)
        ceiling = row.framework_ceiling_amount
        utilization = (
            round(float(realized_spend / ceiling), 4) if ceiling and ceiling > 0 else None
        )
        results.append(
            FrameworkResponse(
                act_id=str(row.id),
                process_id=str(row.process_id) if row.process_id else None,
                public_id=row.public_id,
                title=row.title or row.process_title or row.public_id or "Framework agreement",
                buyer_id=str(row.buyer_entity_id) if row.buyer_entity_id else None,
                buyer_name=row.buyer_name,
                cpv_codes=cpv_codes,
                status=status,
                publication_date=row.publication_date,
                valid_from=row.start_date,
                valid_until=row.end_date,
                days_to_expiry=(row.end_date - today).days if row.end_date else None,
                ceiling_amount=ceiling,
                realized_spend=realized_spend,
                utilization=utilization,
                call_off_count=call_off_count,
                suppliers=suppliers,
                buyer_count=max(buyer_count, 1 if row.buyer_entity_id else 0),
                relevance_score=framework_relevance_score(
                    cpv_codes=cpv_codes,
                    profile_cpv_prefixes=cpvs,
                    realized_spend=realized_spend,
                    ceiling_amount=ceiling,
                    status=status,
                ),
                official_identifier=official_identifier,
                official_url=official_url,
                watched=row.watch_id is not None,
                watch_id=str(row.watch_id) if row.watch_id else None,
                notify_before_days=row.notify_before_days,
            )
        )
    results.sort(key=lambda item: (item.relevance_score, item.realized_spend), reverse=True)
    return FrameworkListResponse(
        generated_at=datetime.now(timezone.utc),
        summary={
            "framework_count": len(results),
            "active_count": sum(item.status == "ACTIVE" for item in results),
            "reopening_count": sum(item.status == "REOPENING" for item in results),
            "realized_spend": str(sum((item.realized_spend for item in results), Decimal(0))),
            "ceiling_value": str(
                sum((item.ceiling_amount or Decimal(0) for item in results), Decimal(0))
            ),
            "supplier_count": len(
                {supplier.entity_id for item in results for supplier in item.suppliers}
            ),
        },
        frameworks=results,
        methodology=[
            "Το ανώτατο ποσό της συμφωνίας-πλαίσιο φαίνεται χωριστά και δεν μετριέται ποτέ ως πραγματική δαπάνη.",
            "Η πραγματική δαπάνη μετρά μόνο εκτελεστικές συμβάσεις που συνδέονται ρητά με τη συμφωνία· δεν αρκεί να ανήκουν στον ίδιο διαγωνισμό.",
            "«Ξανανοίγει» σημαίνει ότι η συμφωνία λήγει μέσα σε 180 ημέρες· επιβεβαιώστε τις ημερομηνίες στις επίσημες πηγές.",
        ],
    )


@router.post("/{framework_act_id}/watch", status_code=201)
async def watch_framework(
    framework_act_id: str,
    body: FrameworkWatchRequest,
    user: AuthenticatedUser = Depends(require_role(*_EDIT_ROLES)),
    conn: AsyncConnection = Depends(get_tenant_scoped_conn),
) -> dict[str, str | int]:
    target = parse_uuid_or_422(framework_act_id, label="framework act id")
    exists = (
        await conn.execute(
            sa.select(procurement_acts.c.id).where(
                procurement_acts.c.id == target,
                procurement_acts.c.agreement_type == "FRAMEWORK_AGREEMENT",
            )
        )
    ).scalar_one_or_none()
    if exists is None:
        raise HTTPException(status_code=404, detail="Framework agreement not found")
    workspace_user_id = await ensure_workspace_user(conn, user)
    statement = pg_insert(framework_watches).values(
        id=uuid.uuid4(),
        tenant_id=tenant_uuid(user),
        user_id=workspace_user_id,
        framework_act_id=target,
        notify_before_days=body.notify_before_days,
        email_notifications=body.email_notifications,
    )
    await conn.execute(
        statement.on_conflict_do_update(
            index_elements=[
                framework_watches.c.tenant_id,
                framework_watches.c.framework_act_id,
            ],
            set_={
                "notify_before_days": statement.excluded.notify_before_days,
                "user_id": workspace_user_id,
                "email_notifications": body.email_notifications,
            },
        )
    )
    rule_id = (await conn.execute(sa.select(framework_watches.c.alert_rule_id).where(
        framework_watches.c.tenant_id == tenant_uuid(user), framework_watches.c.framework_act_id == target,
    ))).scalar_one_or_none()
    if rule_id:
        await conn.execute(alert_rules.update().where(alert_rules.c.id == rule_id).values(
            user_id=workspace_user_id,
            delivery_channels=['IN_APP', 'EMAIL'] if body.email_notifications else ['IN_APP'],
        ))
        await conn.execute(alert_delivery_targets.delete().where(
            alert_delivery_targets.c.alert_rule_id == rule_id,
            alert_delivery_targets.c.channel_type == 'EMAIL',
        ))
        if body.email_notifications and user.email:
            await conn.execute(alert_delivery_targets.insert().values(
                id=uuid.uuid4(), alert_rule_id=rule_id, channel_type='EMAIL', target=user.email,
            ))
    return {"framework_act_id": str(target), "notify_before_days": body.notify_before_days}


@router.delete("/{framework_act_id}/watch", status_code=204)
async def unwatch_framework(
    framework_act_id: str,
    user: AuthenticatedUser = Depends(require_role(*_EDIT_ROLES)),
    conn: AsyncConnection = Depends(get_tenant_scoped_conn),
) -> Response:
    target = parse_uuid_or_422(framework_act_id, label="framework act id")
    await conn.execute(alert_rules.update().where(alert_rules.c.id.in_(
        sa.select(framework_watches.c.alert_rule_id).where(
            framework_watches.c.tenant_id == tenant_uuid(user), framework_watches.c.framework_act_id == target,
        )
    )).values(is_active=False))
    result = await conn.execute(
        framework_watches.delete().where(
            framework_watches.c.tenant_id == tenant_uuid(user),
            framework_watches.c.framework_act_id == target,
        )
    )
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="Framework watch not found")
    return Response(status_code=204)
