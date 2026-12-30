"""Authenticated per-lot decision desk."""

import json
from datetime import date, datetime, timezone
from typing import Annotated
from uuid import UUID

import sqlalchemy as sa
from pydantic import AwareDatetime, BaseModel, Field
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.auth.jwt_verifier import AuthenticatedUser
from services.analytics.bid_scenarios import (
    Criterion,
    alternatives,
    concerns,
    Participation,
    Scenario,
    calculate,
    market,
    technical,
)
from services.analytics.decision_network import Link, network
from services.analytics.event_windows import Event, timeline
from services.analytics.win_forecast import forecast
from services.product.tender_pages import scoring_sources
from services.product.outcomes import award_evidence, reconcile
from services.product.bid_journal import (
    against_the_odds,
    Correction,
    Pursuit,
    by_route,
    corrected,
    latest,
    Outcome,
    Submission,
    check_transition,
    portfolio,
)
from services.product.notices import AccessReview, scope_info, access_checks
from services.product.qualification import Capability, Review, evidence
from services.product.proof import evidence_suggestions, proof_ids, proof_problem
from services.product.submission import (
    Binding,
    proposal_inventory,
    Control,
    preflight,
    review_zip,
)
from services.product.tender_decision import (
    decide_tender,
    load_requirements,
    load_tender,
)
from ..auth import require_role
from ..db import get_tenant_scoped_conn
from ..workspace import ensure_workspace_user, tenant_uuid

router = APIRouter(prefix="/v1/decisions", tags=["bids"])
Access = Annotated[
    AuthenticatedUser, Depends(require_role("OWNER", "ADMIN", "BID_MANAGER", "ANALYST"))
]
Connection = Annotated[AsyncConnection, Depends(get_tenant_scoped_conn)]
Command = Annotated[
    Submission
    | Pursuit
    | Correction
    | Outcome
    | Capability
    | AccessReview
    | Review
    | Link
    | Scenario
    | Criterion
    | Participation
    | Event
    | Binding
    | Control,
    Body(discriminator="kind"),
]


async def scope(conn, user, process_id, lot, *, write=False):
    key = dict(tenant=tenant_uuid(user), process=process_id, lot=lot.strip())
    if not key["lot"]:
        raise HTTPException(422, "Lot is required")
    sql = """SELECT p.company_afm, w.decision, w.submission_due_at
             FROM bid_workspaces w LEFT JOIN business_profiles p USING(tenant_id)
             WHERE w.tenant_id=:tenant AND w.process_id=:process"""
    workspace = (
        (await conn.execute(sa.text(sql + (" FOR UPDATE OF w" if write else "")), key))
        .mappings()
        .first()
    )
    if not workspace:
        raise HTTPException(404, "Bid workspace missing")
    if not workspace["company_afm"]:
        raise HTTPException(409, "Συμπληρώστε το ΑΦΜ της εταιρείας στο προφίλ.")
    key["afm"] = workspace["company_afm"]
    rows = (
        (
            await conn.execute(
                sa.text("""
        SELECT seq, process_id,lot, actor_id, recorded_at, kind, payload FROM bid_journal
        WHERE tenant_id=:tenant AND company_afm=:afm AND process_id=:process AND lot=:lot ORDER BY seq
    """),
                key,
            )
        )
        .mappings()
        .all()
    )
    return key, workspace, rows


async def history_for(conn, key):
    rows = (
        (
            await conn.execute(
                sa.text("""
      SELECT seq,process_id,lot,recorded_at,kind,payload FROM bid_journal WHERE tenant_id=:tenant
      AND company_afm=:afm AND kind IN ('SUBMISSION','OUTCOME','CORRECTION','PURSUIT','SCENARIO') ORDER BY seq
    """),
                key,
            )
        )
        .mappings()
        .all()
    )
    return corrected(rows)


@router.get("/{process_id}")
async def desk(
    process_id: UUID,
    conn: Connection,
    user: Access,
    lot: str = Query("ALL", min_length=1, max_length=80),
):
    key, workspace, rows = await scope(conn, user, process_id, lot)
    history = await history_for(conn, key)
    lots = (
        (
            await conn.execute(
                sa.text("""
        SELECT DISTINCT lot FROM bid_journal WHERE tenant_id=:tenant AND company_afm=:afm AND process_id=:process
        ORDER BY lot
    """),
                key,
            )
        )
        .scalars()
        .all()
    )
    terms = await load_requirements(
        conn, process_id=process_id, tenant_id=key["tenant"], lot=key["lot"]
    )
    library = await evidence(conn, key)
    for term in terms:
        term["matching"] = evidence_suggestions(term, library)
    plan = latest(rows, "SCENARIO")
    prediction = (
        forecast(history, process_id, plan) if not latest(rows, "SUBMISSION") else None
    )
    official = await scope_info(conn, key)
    # Lot estimates do not carry a reliable tax basis. Never use these as a
    # net price automatically.
    official["lot_estimates"] = (
        (
            await conn.execute(
                sa.text("""
      SELECT btrim(source_lot_id) AS lot, title, estimated_value, currency
      FROM procurement_lots WHERE act_id=:notice ORDER BY source_lot_id
    """),
                {"notice": official["notice"]},
            )
        )
        .mappings()
        .all()
    )
    if plan and (
        plan["economics"]["technical"] != technical(rows)
        or plan.get("version") != official["version"]
    ):
        prediction = None
    awards = await award_evidence(conn, key)
    current = corrected(rows)
    overrides = (
        (
            await conn.execute(
                sa.text("""
        SELECT process_id, lot FROM (
            SELECT DISTINCT ON (process_id, lot) process_id, lot, status FROM tender_marks
            WHERE tenant_id=:tenant AND company_afm=:afm AND kind='OVERRIDE' ORDER BY process_id, lot, seq DESC
        ) latest WHERE status='ACTIVE'
    """),
                key,
            )
        )
        .mappings()
        .all()
    )
    return dict(
        against_the_odds=against_the_odds(history, overrides),
        awards=awards,
        reconciliation=reconcile(awards, latest(current, "OUTCOME")),
        routes=by_route(history),
        sections=await proposal_inventory(conn, key),
        alternatives=alternatives(rows),
        official=official,
        scoring_sources=await scoring_sources(conn, official["files"]),
        forecast=prediction,
        technical=technical(rows),
        terms=terms,
        capabilities=library,
        company=key["afm"],
        lots=lots,
        entries=rows,
        portfolio=portfolio(history),
    )


@router.post("/{process_id}", status_code=201)
async def record(process_id: UUID, command: Command, conn: Connection, user: Access):
    key, workspace, rows = await scope(conn, user, process_id, command.lot, write=True)
    try:
        check_transition(command, corrected(rows))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    payload = command.model_dump(mode="json")
    info = await scope_info(conn, key)
    if (
        info["lots"]
        and command.lot not in info["lots"]
        and not isinstance(command, (Link, Event, Capability))
    ):
        raise HTTPException(409, "Choose a lot from the latest notice")
    if isinstance(command, Correction):
        current = corrected(rows)
        old = next((r for r in current if r["seq"] == command.replaces), None)
        new = command.replacement
        if not old or old["kind"] != new.kind or new.lot != key["lot"]:
            raise HTTPException(
                409, "Choose the current submission or outcome in this lot"
            )
        try:
            others = [r for r in current if r["seq"] != command.replaces]
            check_transition(new, others)
            if isinstance(new, Submission) and latest(others, "OUTCOME"):
                check_transition(
                    Outcome.model_validate(
                        {
                            k: v
                            for k, v in latest(others, "OUTCOME").items()
                            if k in Outcome.model_fields
                        }
                    ),
                    [dict(kind="SUBMISSION", payload=payload["replacement"])],
                )
        except ValueError as exc:
            raise HTTPException(409, "Invalid corrected dates") from exc
    if isinstance(command, Pursuit):
        if latest(rows, "SUBMISSION"):
            raise HTTPException(409, "Already submitted")
        options = [r for r in rows if r["kind"] == "SCENARIO"]
        selected = next(
            (
                r
                for r in reversed(options)
                if not command.scenario or r["seq"] == command.scenario
            ),
            None,
        )
        if (command.scenario or command.choice == "BID") and not selected:
            raise HTTPException(409, "Choose a saved scenario for this lot")
        if selected and selected != options[-1]:
            # Re-evaluate the selected alternative with today's evidence, preserving the original snapshot.
            original = selected["payload"]
            clone = Scenario.model_validate(
                {k: v for k, v in original.items() if k in Scenario.model_fields}
            )
            copy = await record(process_id, clone, conn, user)
            key, workspace, rows = await scope(conn, user, process_id, command.lot)
            payload["selected_copy"] = copy["seq"]
        plan = latest(rows, "SCENARIO")
        assessment = await assess(
            conn,
            key,
            rows,
            plan,
            forecast(await history_for(conn, key), process_id, plan),
        )
        payload.update(
            assessment=assessment,
            scenario=selected["seq"] if selected else None,
            route=info["procedure"] or "UNKNOWN",
            version=info["version"],
        )
    if isinstance(command, AccessReview):
        payload["version"] = info["version"]
    if isinstance(command, Binding):
        section = next(
            (
                s
                for s in await proposal_inventory(conn, key)
                if s["id"] == command.target
            ),
            None,
        )
        if not section and not any(f["id"] == command.target for f in info["files"]):
            raise HTTPException(422, "Unknown section or file")
        payload.update(
            version=info["version"],
            section_version=section["current_version"] if section else None,
        )
    if isinstance(command, Control):
        report, _ = await preflight(conn, key, workspace, rows)
        if command.check == "PRICE" and command.status == "CONFIRMED":
            from decimal import Decimal

            if not command.checked_net or command.checked_net != Decimal(
                report["manifest"]["offer_net"] or 0
            ):
                raise HTTPException(
                    409, "The checked price must match the selected offer"
                )
        if command.revision != report["revision"]:
            raise HTTPException(409, "Proposal changed. Refresh preflight.")
    if isinstance(command, Scenario):
        if latest(rows, "SUBMISSION"):
            raise HTTPException(409, "Cannot reprice a submitted bid")
        payload["version"] = info["version"]
        payload["buyer"] = str(
            (
                await conn.execute(
                    sa.text(
                        "SELECT buyer_entity_id FROM procurement_processes WHERE id=:process"
                    ),
                    key,
                )
            ).scalar()
            or ""
        )
        payload["route"] = info["procedure"] or "UNKNOWN"
        payload["economics"] = calculate(command, rows)
        payload["forecast"] = forecast(
            await history_for(conn, key), process_id, payload
        )
        payload["assessment"] = await assess(
            conn, key, rows, payload, payload["forecast"]
        )
    if (
        isinstance(command, (Link, Participation, Event))
        and command.company
        and not (
            await conn.execute(
                sa.text(
                    "SELECT 1 FROM entities WHERE id=:company AND entity_type='COMPANY'"
                ),
                {"company": command.company},
            )
        ).scalar()
    ):
        raise HTTPException(422, "Unknown company ID")
    if isinstance(command, Link) and command.act:
        if not (
            await conn.execute(
                sa.text(
                    "SELECT 1 FROM procurement_acts WHERE id=:act AND process_id=:process"
                ),
                dict(key, act=command.act),
            )
        ).scalar():
            raise HTTPException(422, "Act is outside this process")
    for company in (
        getattr(command, "partner_id", None),
        getattr(command, "principal", None),
        UUID(command.subject_id[8:])
        if isinstance(command, Link) and command.subject_id.startswith("company:")
        else None,
    ):
        if (
            company
            and not (
                await conn.execute(
                    sa.text(
                        "SELECT 1 FROM entities WHERE id=:id AND entity_type='COMPANY'"
                    ),
                    dict(id=company),
                )
            ).scalar()
        ):
            raise HTTPException(422, "Unknown company")
    if isinstance(command, Review):
        terms = await load_requirements(
            conn, process_id=process_id, tenant_id=key["tenant"], lot=key["lot"]
        )
        term = next((t for t in terms if t["term"] == command.term), None)
        if term is None:
            raise HTTPException(409, "Requirement changed or missing")
        if command.status == "MET":
            library = {p["seq"]: p for p in await evidence(conn, key)}
            problem = proof_problem(
                term, payload, [library.get(i, {}) for i in proof_ids(payload)]
            )
            if problem:
                raise HTTPException(409, problem)
    if isinstance(
        command,
        (Capability, Review, AccessReview, Scenario, Criterion, Submission, Binding),
    ):
        sql = "DELETE FROM tender_verdicts WHERE tenant_id=:tenant"
        await conn.execute(
            sa.text(
                sql
                if isinstance(command, Capability)
                else sql + " AND process_id=:process"
            ),
            key,
        )
    if isinstance(command, Outcome):
        payload["reconciliation"] = reconcile(await award_evidence(conn, key), payload)
    if isinstance(command, Submission):
        payload["route"] = info["procedure"] or "UNKNOWN"
        payload["scenario"] = next(
            (r["seq"] for r in reversed(rows) if r["kind"] == "SCENARIO"), None
        )
        payload["pursuit"] = next(
            (r["seq"] for r in reversed(rows) if r["kind"] == "PURSUIT"), None
        )
        payload["workspace_decision"] = workspace["decision"]
        payload["verdict_at_entry"] = (
            await conn.execute(
                sa.text("""
            SELECT jsonb_build_object('verdict', verdict, 'rule', decided_by, 'computed_at', computed_at)
            FROM tender_verdicts WHERE tenant_id=:tenant AND process_id=:process
        """),
                key,
            )
        ).scalar()
    actor = await ensure_workspace_user(conn, user)
    return await append_entry(conn, key, actor, payload)


async def append_entry(conn, key, actor, payload):
    seq = (
        await conn.execute(
            sa.text("""
        INSERT INTO bid_journal(tenant_id,company_afm,process_id,lot,actor_id,kind,payload)
        VALUES (:tenant,:afm,:process,:lot,:actor,:kind,CAST(:payload AS jsonb)) RETURNING seq
    """),
            dict(key, actor=actor, kind=payload["kind"], payload=json.dumps(payload)),
        )
    ).scalar_one()
    return {"seq": seq}


async def research_key(conn, user, process_id):
    # Research on a historic award must not create a bid. With no company
    # profile the public graph remains available and no private rows match.
    tenant = tenant_uuid(user)
    record = (
        await conn.execute(
            sa.text("""
        SELECT b.company_afm FROM procurement_processes p
        LEFT JOIN business_profiles b ON b.tenant_id=:tenant WHERE p.id=:process
    """),
            dict(tenant=tenant, process=process_id),
        )
    ).first()
    if not record:
        raise HTTPException(404, "Δεν βρέθηκε διαδικασία.")
    return dict(process=process_id, tenant=tenant, afm=record.company_afm)


@router.get("/buyers/{buyer_id}/network")
async def buyer_graph(
    buyer_id: UUID, conn: Connection, user: Access, at: date | None = None
):
    day = at or date.today()
    process_id = (
        await conn.execute(
            sa.text("""
        SELECT p.id FROM procurement_processes p
        LEFT JOIN process_rollups r ON r.process_id=p.id
        WHERE p.buyer_entity_id=:buyer AND (r.first_award_on IS NULL OR r.first_award_on<=:day)
        ORDER BY r.first_award_on DESC NULLS LAST, p.id LIMIT 1
    """),
            dict(buyer=buyer_id, day=day),
        )
    ).scalar()
    if not process_id:
        raise HTTPException(
            404, "Δεν βρέθηκαν διαδικασίες του φορέα για την ημερομηνία."
        )
    key = await research_key(conn, user, process_id)
    return await network(conn, key, day, whole_buyer=True)


@router.get("/{process_id}/people")
async def lookup(
    process_id: UUID,
    conn: Connection,
    user: Access,
    q: str = Query(min_length=2, max_length=100),
    people: bool = False,
):
    key, _, _ = await scope(conn, user, process_id, "ALL")
    # Only explicit stable identifiers can join records. A shared display
    # name (including a registry officer's name) is never an identity key.
    args = dict(
        key,
        term=q.strip().replace("!", "!!").replace("%", "!%").replace("_", "!_"),
        number=q.strip(),
    )
    if len(args["number"]) < 2:
        return []
    if people:
        return (
            (
                await conn.execute(
                    sa.text("""
          SELECT DISTINCT ON (id) id, name, reference FROM (
            SELECT payload->>'subject_id' AS id, payload->>'subject' AS name,
                   payload->>'source' AS reference, seq
            FROM bid_journal WHERE tenant_id=:tenant AND company_afm=:afm AND kind='LINK'
              AND payload->>'subject_id' NOT LIKE 'company:%'
              AND payload->>'subject' ILIKE '%' || :term || '%' ESCAPE '!'
            UNION ALL
            SELECT 'signer:' || uid, concat_ws(' ', first_name, last_name),
                   'Διαύγεια · ' || organization_uid, 0
            FROM diavgeia_signers
            WHERE concat_ws(' ', first_name, last_name) ILIKE '%' || :term || '%' ESCAPE '!'
          ) choices ORDER BY id, seq DESC LIMIT 20
        """),
                    args,
                )
            )
            .mappings()
            .all()
        )
    return (
        (
            await conn.execute(
                sa.text("""
        SELECT DISTINCT e.id, e.canonical_name AS name, i.value_normalized AS reference
        FROM entities e LEFT JOIN entity_identifiers i ON i.entity_id=e.id
          AND i.scheme='AFM' AND i.is_current
        WHERE e.entity_type='COMPANY' AND (e.canonical_name ILIKE '%' || :term || '%' ESCAPE '!'
                                           OR i.value_normalized=:number)
        ORDER BY name,e.id LIMIT 20
    """),
                args,
            )
        )
        .mappings()
        .all()
    )


@router.get("/{process_id}/network")
async def graph(
    process_id: UUID, conn: Connection, user: Access, at: date | None = None
):
    key = await research_key(conn, user, process_id)
    return await network(conn, key, at or date.today())


@router.get("/{process_id}/market")
async def competition(
    process_id: UUID,
    conn: Connection,
    user: Access,
    lot: str = Query("ALL", max_length=80),
):
    key, _, _ = await scope(conn, user, process_id, lot)
    return await market(conn, key)


@router.get("/{process_id}/events/{seq}")
async def compare_event(process_id: UUID, seq: int, conn: Connection, user: Access):
    key, _, _ = await scope(conn, user, process_id, "ALL")
    event = (
        await conn.execute(
            sa.text("""
        SELECT payload FROM bid_journal WHERE tenant_id=:tenant AND company_afm=:afm AND process_id=:process
            AND kind='EVENT' AND seq=:seq
    """),
            dict(key, seq=seq),
        )
    ).scalar()
    if not event:
        raise HTTPException(404, "Unknown event")
    return await timeline(conn, key, Event.model_validate(event))


@router.get("/{process_id}/preflight")
async def readiness(
    process_id: UUID,
    conn: Connection,
    user: Access,
    lot: str = Query("ALL", max_length=80),
):
    key, workspace, rows = await scope(conn, user, process_id, lot)
    report, _ = await preflight(conn, key, workspace, rows)
    return report


@router.get("/{process_id}/review.zip")
async def download_review(
    process_id: UUID,
    conn: Connection,
    user: Access,
    revision: str,
    lot: str = Query("ALL", max_length=80),
):
    key, workspace, rows = await scope(conn, user, process_id, lot, write=True)
    report, sections = await preflight(conn, key, workspace, rows)
    if revision != report["revision"] or not report["ready"]:
        raise HTTPException(409, "Recheck pending conditions and proposal revision")
    return Response(
        review_zip(report, sections),
        media_type="application/zip",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": 'attachment; filename="procintel-internal-review.zip"',
        },
    )


async def assess(conn, key, rows, plan, prediction):
    """The market rule is one input. An invalid scenario cannot become a Go."""
    process, tenant = key["process"], key["tenant"]
    terms = await load_requirements(
        conn, process_id=process, tenant_id=tenant, lot=key["lot"]
    )
    tender = await load_tender(conn, process_id=process, tenant_id=tenant)
    if not tender:
        raise HTTPException(404, "Unknown tender")
    advice, signals = await decide_tender(
        conn,
        tender=tender,
        requirements=terms,
        process_id=process,
        tenant_id=tenant,
        plan=plan,
        lot=key["lot"],
    )
    action = advice.verdict
    checks = {}
    version = None
    if plan and plan.get("version"):
        version = (await scope_info(conn, key))["version"]
        checks = await access_checks(conn, key, version)
    issues = concerns(plan, rows, terms, prediction, version, checks)
    if advice.verdict == "GO_WITH_PARTNER" and not (plan and plan.get("partner_id")):
        issues.append("Απαιτείται τεκμηριωμένος συνεργάτης για τους ακάλυπτους όρους.")
    if issues and action in ("GO", "GO_WITH_PARTNER"):
        action = "CONSIDER"
    if latest(rows, "SUBMISSION"):
        action = "SUBMITTED"
    answers = {a.key: a.answer for a in advice.answers}
    uncovered = [t["title"] for t in terms if t["mandatory"] and t["status"] != "MET"]
    steps = [f"Τεκμηριώστε τον όρο · {title}" for title in uncovered]
    if not terms:
        steps.append("Συμπληρώστε τους όρους από όλα τα ισχύοντα έγγραφα.")
    steps.extend(issues)
    if (
        plan
        and plan["economics"].get("expected_profit") is not None
        and plan["economics"]["expected_profit"] <= 0
    ):
        candidates = [
            p for p in alternatives(rows) if p["partner"] and (p["assumed"] or 0) > 0
        ]
        if candidates:
            steps.append(
                f"Εξετάστε το σενάριο συνεργασίας #{candidates[0]['seq']} και ελέγξτε τις παραδοχές του."
            )
    if (
        action in ("CHECK_INVITATION", "WATCH")
        or advice.decided_by == "COMMERCIAL_REVIEW"
        or advice.decided_by
        in (
            "FRAMEWORK_CALL_OFF",
            "LOT_UNRESOLVED",
        )
    ):
        steps.append(advice.headline)
    links = {
        (p["subject_id"], p["relation"], p["start"], p.get("company"), p.get("act")): p
        for r in rows
        if r["kind"] == "LINK"
        for p in (r["payload"],)
    }
    roles = {p["subject_id"] for p in links.values() if p["state"] == "DOCUMENTED"}
    return dict(
        action=action,
        steps=list(dict.fromkeys(steps)),
        evaluated_at=datetime.now(timezone.utc).isoformat(),
        dimensions=dict(
            eligibility=answers.get("can_bid"),
            technical=technical(rows),
            market=answers.get("can_win"),
            competition=answers.get("rivals"),
            financial=dict(
                payment=answers.get("buyer"), economics=plan and plan["economics"]
            ),
            relationships=dict(
                subjects_in_journal=len(roles),
                events=sum(r["kind"] == "EVENT" for r in rows),
                scored=False,
            ),
        ),
        eligibility="REVIEW"
        if any(t["mandatory"] and t["status"] != "MET" for t in terms)
        or not any(t["mandatory"] for t in terms)
        or advice.verdict in ("WATCH", "CHECK_INVITATION", "SKIP", "GO_WITH_PARTNER")
        or advice.decided_by
        in (
            "VERIFY_INVITATION",
            "FRAMEWORK_CALL_OFF",
            "LOT_UNRESOLVED",
            "JOINT_REFUSED",
        )
        else "EVIDENCED",
        feasibility="REVIEW" if issues else "PASS",
        market_rule=advice.decided_by,
        reason=advice.headline,
        issues=issues,
        partner_for=advice.partner_for,
        eligible_terms=sum(t["mandatory"] and t["status"] == "MET" for t in terms),
        mandatory_terms=sum(t["mandatory"] for t in terms),
        compared=signals.group_size if signals else 0,
        as_of=signals.as_of.isoformat() if signals else None,
    )


@router.get("/{process_id}/assessment")
async def assessment(
    process_id: UUID,
    conn: Connection,
    user: Access,
    lot: str = Query("ALL", max_length=80),
):
    key, _, rows = await scope(conn, user, process_id, lot)
    plan = latest(rows, "SCENARIO")
    return await assess(
        conn, key, rows, plan, forecast(await history_for(conn, key), process_id, plan)
    )


@router.post("/{process_id}/history", status_code=201)
async def import_history(
    process_id: UUID,
    entries: Annotated[list[Submission | Outcome], Body(min_length=1, max_length=200)],
    conn: Connection,
    user: Access,
):
    """Atomic import for a workspace. Receipt dates do not backdate the journal."""
    inserted = []
    for entry in entries:
        result = await record(process_id, entry, conn, user)
        inserted.append(result["seq"])
    return {"inserted": inserted}


class FollowUp(BaseModel):
    lot: str = Field(min_length=1, max_length=80)
    step: str = Field(min_length=1, max_length=5000)
    due_at: AwareDatetime


@router.post("/{process_id}/follow-up", status_code=201)
async def follow_up(process_id: UUID, task: FollowUp, conn: Connection, user: Access):
    from .bids import BidTaskCreate, create_bid_task

    key, _, rows = await scope(conn, user, process_id, task.lot, write=True)
    info = await scope_info(conn, key)
    if task.due_at <= datetime.now(timezone.utc) or (
        info["deadline"] and task.due_at > info["deadline"]
    ):
        raise HTTPException(422, "Choose a future due date within the bid window")
    assessment = await assess(
        conn,
        key,
        rows,
        latest(rows, "SCENARIO"),
        forecast(await history_for(conn, key), process_id, latest(rows, "SCENARIO")),
    )
    if task.step not in assessment["steps"] or assessment["action"] == "SUBMITTED":
        raise HTTPException(409, "Refresh the assessment")
    actor = await ensure_workspace_user(conn, user)
    title = f"[{task.lot}] {task.step}"[:500]
    if (
        await conn.execute(
            sa.text("""
      SELECT 1 FROM bid_tasks t JOIN bid_workspaces w ON w.id=t.bid_workspace_id
      WHERE t.tenant_id=:tenant AND w.process_id=:process AND t.title=:title
        AND t.assigned_user_id=:actor AND t.status IN ('TODO','IN_PROGRESS')
    """),
            dict(key, actor=actor, title=title),
        )
    ).scalar():
        raise HTTPException(409, "Task already assigned")
    body = BidTaskCreate(
        title=title, description=task.step, assigned_user_id=actor, due_at=task.due_at
    )
    return await create_bid_task(process_id, body, conn, user)
