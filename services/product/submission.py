"""Version-bound preflight for an internal review copy. Never sends a bid."""

from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import re
from typing import Literal
from uuid import UUID
from zipfile import ZipFile, ZIP_DEFLATED

import sqlalchemy as sa
from pydantic import Field

from services.analytics.bid_scenarios import technical, concerns
from services.analytics.bid_signals import procedure_category
from services.analytics.repeat_purchase import is_framework_call_off
from .notices import scope_info, access_checks
from .bid_journal import Entry, Text, latest, Price
from .proposals import render_proposal_docx
from .tender_decision import load_requirements, load_tender

REQUIRED = {"ANNEXES", "SIGNATURES", "ESPD", "CLARIFICATIONS", "PRICE", "TERMS"}


class Binding(Entry):
    kind: Literal["BINDING"]
    target: UUID
    status: Literal["INCLUDE", "EXCLUDE", "PENDING"]
    note: Text


async def proposal_inventory(conn, key):
    return (
        (
            await conn.execute(
                sa.text("""
      SELECT s.id,s.title,s.current_version,s.requirement_id FROM proposal_sections s
      JOIN bid_workspaces w ON w.id=s.bid_workspace_id WHERE s.tenant_id=:tenant
      AND w.tenant_id=:tenant AND w.process_id=:process ORDER BY s.display_order,s.id
    """),
                key,
            )
        )
        .mappings()
        .all()
    )


class Control(Entry):
    kind: Literal["CONTROL"]
    check: Literal["ANNEXES", "SIGNATURES", "ESPD", "CLARIFICATIONS", "PRICE", "TERMS"]
    status: Literal["CONFIRMED", "BLOCKED", "NOT_APPLICABLE"]
    note: Text
    checked_net: Price | None = None
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")


def inspect_package(
    *,
    key,
    workspace,
    rows,
    terms,
    sections,
    tender,
    closed,
    now,
    extra=(),
    official=None,
    bindings=None,
):
    problems = list(extra)
    deadline = tender["deadline"] if tender else None
    if not deadline or deadline <= now or closed:
        problems.append("Χρειάζεται ανοικτή πρόσκληση και ισχύουσα προθεσμία.")
    if workspace["decision"] != "BID":
        problems.append("Απαιτείται απόφαση BID.")
    if latest(rows, "SUBMISSION"):
        problems.append("Η υποβολή έχει ήδη καταγραφεί.")
    mandatory = [t for t in terms if t["mandatory"]]
    if not mandatory:
        problems.append("Λείπει πίνακας απαιτήσεων.")
    answers = {str(s["requirement_id"]): s for s in sections}
    matrix = []
    for t in mandatory:
        section = answers.get(str(t["id"]))
        if t["status"] != "MET" or not t.get("proof"):
            problems.append(f"Κενό τεκμηρίωσης · {t['title']}")
        if not section:
            problems.append(f"Λείπει ενότητα πρότασης · {t['title']}")
        elif not any(
            (
                (c.get("excerpt") or "").strip()
                or (c.get("document_id") and c.get("page"))
            )
            and (
                not t.get("evidence_document_id")
                or str(t["evidence_document_id"]) == str(c.get("document_id"))
            )
            and (not t.get("evidence_page") or c.get("page") == t["evidence_page"])
            for c in section["citations"]
        ):
            problems.append(f"Λείπει παραπομπή · {t['title']}")
        if (
            t.get("evidence_document_id")
            and official
            and (bindings or {}).get(str(t["evidence_document_id"]), {}).get("status")
            != "INCLUDE"
        ):
            problems.append(f"Αντιστοιχίστε το έγγραφο του όρου · {t['title']}")
        matrix.append(
            dict(
                term=t["term"],
                title=t["title"],
                review=t.get("review"),
                reviewer=t.get("reviewed_by"),
                reason=t.get("review_reason"),
                source=t.get("review_source"),
                proof=t.get("proof"),
                proof_ids=t.get("proof_ids", []),
                document=t.get("evidence_document_id"),
                page=t.get("evidence_page"),
                excerpt=t.get("source_excerpt"),
                section=section["id"] if section else None,
            )
        )
    for section in sections:
        if (
            section["status"] != "APPROVED"
            or not section["body"].strip()
            or re.search(r"\b(TODO|TBD|FIXME)\b", section["body"], re.I)
        ):
            problems.append(f"Ανολοκλήρωτη ενότητα · {section['title']}")
    plan = latest(rows, "SCENARIO")
    if not plan:
        problems.append("Λείπει τελικό σενάριο τιμής.")
    else:
        problems.extend(plan["economics"]["blockers"])
        if plan["economics"]["technical"] != technical(rows):
            problems.append("Ανανεώστε την τιμή μετά την αλλαγή τεχνικής αξιολόγησης.")
    manifest = dict(
        company=key["afm"],
        process=key["process"],
        lot=key["lot"],
        deadline=deadline,
        decision=workspace["decision"],
        official=official,
        bindings=bindings,
        exceptions=[
            dict(
                term=t["term"],
                review=t.get("review"),
                reviewer=t.get("reviewed_by"),
                reason=t.get("review_reason"),
                source=t.get("review_source"),
            )
            for t in terms
            if t["status"] == "NOT_APPLICABLE"
        ],
        matrix=matrix,
        offer_net=plan and plan["offer_net"],
        decisions=[
            r["seq"]
            for r in rows
            if r["kind"]
            in ("SCENARIO", "CRITERION", "REVIEW", "ACCESS", "BINDING", "PURSUIT")
        ],
        sections=[
            dict(
                id=s["id"],
                version=s["current_version"],
                updated_at=s["updated_at"],
                citations=s["citations"],
                body_digest=sha256(s["body"].encode()).hexdigest(),
            )
            for s in sections
        ],
    )
    revision = sha256(
        json.dumps(manifest, default=str, sort_keys=True).encode()
    ).hexdigest()
    checks = {
        r["payload"]["check"]: dict(
            r["payload"], actor=r["actor_id"], at=r["recorded_at"]
        )
        for r in rows
        if r["kind"] == "CONTROL" and r["payload"]["revision"] == revision
    }
    pending = sorted(
        k
        for k in REQUIRED
        if k not in checks
        or checks[k]["status"] == "BLOCKED"
        or (
            checks[k]["status"] == "NOT_APPLICABLE"
            and k in ("TERMS", "PRICE", "SIGNATURES")
        )
    )
    return dict(
        revision=revision,
        manifest=manifest,
        checks=checks,
        blockers=list(dict.fromkeys(problems)),
        pending=pending,
        ready=not problems and not pending,
    )


async def preflight(conn, key, workspace, rows):
    terms = await load_requirements(
        conn, tenant_id=key["tenant"], process_id=key["process"], lot=key["lot"]
    )
    tender = await load_tender(conn, tenant_id=key["tenant"], process_id=key["process"])
    sections = (
        (
            await conn.execute(
                sa.text("""
        SELECT s.* FROM proposal_sections s JOIN bid_workspaces w ON w.id=s.bid_workspace_id
        WHERE w.tenant_id=:tenant AND w.process_id=:process AND s.tenant_id=:tenant
        ORDER BY s.display_order,s.id
    """),
                key,
            )
        )
        .mappings()
        .all()
    )
    info = await scope_info(conn, key)
    access = await access_checks(conn, key, info["version"])
    problems = list(info["issues"])
    if info["agreement"] == "CALL_OFF" or is_framework_call_off(
        info.get("title") or ""
    ):
        if access.get("FRAMEWORK") != "CONFIRMED":
            problems.append("Ελέγξτε την ένταξη στη συμφωνία πλαίσιο.")
    elif (
        procedure_category(info["procedure"]) == "DIRECT"
        and access.get("INVITATION") != "CONFIRMED"
    ):
        problems.append("Χρειάζεται επιβεβαίωση πρόσκλησης για το ΑΦΜ.")
    plan = latest(rows, "SCENARIO")
    choice = latest(rows, "PURSUIT")
    if choice and (
        choice["choice"] != "BID" or choice.get("version") != info["version"]
    ):
        problems.append("Ελέγξτε την απόφαση συμμετοχής για την τρέχουσα έκδοση.")
    if (
        choice
        and plan
        and (choice.get("selected_copy") or choice.get("scenario"))
        != next(r["seq"] for r in reversed(rows) if r["kind"] == "SCENARIO")
    ):
        problems.append("Η επιλογή σεναρίου έχει αλλάξει μετά την απόφαση.")
    if plan:
        problems.extend(
            concerns(plan, rows, terms, plan.get("forecast"), info["version"], access)
        )
    decisions = {
        r["payload"]["target"]: r["payload"]
        for r in rows
        if r["kind"] == "BINDING" and r["payload"]["version"] == info["version"]
    }
    if key["lot"] != "ALL":
        sections = [
            s
            for s in sections
            if decisions.get(str(s["id"]), {}).get("status") == "INCLUDE"
            and decisions[str(s["id"])]["section_version"] == s["current_version"]
        ]
    for file in info["files"]:
        if decisions.get(str(file["id"]), {}).get("status") not in (
            "INCLUDE",
            "EXCLUDE",
        ):
            problems.append(f"Ελέγξτε το συνημμένο · {file['title'] or file['id']}")
    cancelled = (
        await conn.execute(
            sa.text("SELECT cancelled FROM process_rollups WHERE process_id=:process"),
            key,
        )
    ).scalar()
    return inspect_package(
        key=key,
        workspace=workspace,
        rows=rows,
        terms=terms,
        sections=sections,
        tender={"deadline": info["deadline"]} if tender and info["notice"] else None,
        closed=info["closed"] or info["cancelled"] or cancelled,
        now=datetime.now(timezone.utc),
        extra=problems,
        official={k: v for k, v in info.items() if k != "acts"},
        bindings=decisions,
    ), sections


def review_zip(report, sections):
    if not report["ready"]:
        raise ValueError("Incomplete package")
    output = BytesIO()
    doc = render_proposal_docx(
        title=f"Πρόταση · {report['manifest']['lot']}",
        sections=[dict(s) for s in sections],
    )
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("proposal.docx", doc)
        archive.writestr(
            "internal-review.json",
            json.dumps(
                dict(report, docx_sha256=sha256(doc).hexdigest()),
                ensure_ascii=False,
                default=str,
                indent=2,
            ),
        )
    return output.getvalue()
