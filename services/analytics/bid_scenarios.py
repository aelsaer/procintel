"""Commercial scenarios, price comparisons and evidence of participation."""

from typing import Literal
from datetime import date
from uuid import UUID
from decimal import Decimal
import sqlalchemy as sa
from pydantic import Field

from services.product.bid_journal import Entry, Money, Price, Text
from services.product.verdict import unit_price_text
from .head_to_head import market_head_to_head
from .unit_prices import tender_unit_prices


class Criterion(Entry):
    kind: Literal["CRITERION"]
    title: Text
    weight: float = Field(ge=0, le=100)
    score: float = Field(ge=0, le=100)
    minimum: float = Field(ge=0, le=100)


class Participation(Entry):
    kind: Literal["PARTICIPATION"]
    company: UUID
    role: Literal[
        "BIDDER",
        "INVITED",
        "LOST",
        "EXCLUDED",
        "WINNER",
        "CONSORTIUM_MEMBER",
        "SUBCONTRACTOR",
        "PARTNER_CANDIDATE",
    ]
    price_net: Price | None = None
    rank: int | None = Field(default=None, ge=1)
    detail: Text
    occurred: date | None = None
    page: int | None = Field(None, ge=1)
    principal: UUID | None = None


class Scenario(Entry):
    kind: Literal["SCENARIO"]
    budget_net: Price
    offer_net: Price
    delivery_cost: Money
    partner_cost: Money
    prep_cost: Money
    partner: Text | None = None
    other_cost: Money = Decimal("0")
    hours: float | None = Field(None, gt=0, le=100000)
    available_hours: float | None = Field(None, ge=0, le=100000)
    formula: Literal["PRICE_ONLY", "WEIGHTED", "UNVERIFIED"] = "UNVERIFIED"
    technical_weight: float | None = Field(None, gt=0, le=100)
    lowest_offer: Price | None = None
    partner_id: UUID | None = None
    commitment: Text | None = None
    family: Text | None = None
    assumed_win_pct: float | None = Field(default=None, ge=0, le=100)


def technical(rows):
    terms = {
        r["payload"]["title"]: r["payload"] for r in rows if r["kind"] == "CRITERION"
    }
    weight = sum(t["weight"] for t in terms.values())
    failed = [
        name for name, t in terms.items() if t["weight"] and t["score"] < t["minimum"]
    ]
    weighted = sum(t["weight"] * t["score"] for t in terms.values())
    return dict(
        weight=weight,
        score=round(weighted / 100, 2) if abs(weight - 100) < 1e-6 else None,
        failed=failed,
    )


def calculate(plan, rows):
    profit = plan.offer_net - plan.delivery_cost - plan.partner_cost - plan.other_cost
    tech = technical(rows)
    reasons = list(tech["failed"])
    if plan.offer_net > plan.budget_net:
        reasons.append("Υπέρβαση προϋπολογισμού")
    if profit <= plan.prep_cost:
        reasons.append("Δεν καλύπτεται το κόστος συμμετοχής")
    if tech["score"] is None and tech["weight"]:
        reasons.append("Τα βάρη των κριτηρίων δεν αθροίζονται σε 100%")
    if (
        plan.hours
        and plan.available_hours is not None
        and plan.hours > plan.available_hours
    ):
        reasons.append("Ανεπαρκείς ελεύθερες ώρες ομάδας.")
    score = None
    if plan.formula == "WEIGHTED":
        if tech["score"] is None or not plan.technical_weight or not plan.lowest_offer:
            reasons.append(
                "Λείπουν κριτήρια, τεχνική βαρύτητα ή συγκρίσιμη χαμηλότερη τιμή."
            )
        else:
            score = round(
                tech["score"] * plan.technical_weight / 100
                + (100 - plan.technical_weight)
                * min(1, float(plan.lowest_offer / plan.offer_net)),
                2,
            )
    if plan.formula == "PRICE_ONLY" and plan.lowest_offer:
        score = round(100 * min(1, float(plan.lowest_offer / plan.offer_net)), 2)
    net = (
        round(profit * Decimal(str(plan.assumed_win_pct)) / 100 - plan.prep_cost, 2)
        if plan.assumed_win_pct is not None
        else None
    )
    return dict(
        combined_score=score,
        expected_per_hour=round(float(net) / plan.hours, 2)
        if plan.hours and net is not None
        else None,
        technical=tech,
        profit=float(profit),
        margin_pct=round(float(100 * profit / plan.offer_net), 2),
        discount_pct=round(float(100 * (1 - plan.offer_net / plan.budget_net)), 2),
        break_even_pct=round(float(100 * plan.prep_cost / profit), 2)
        if profit > 0
        else None,
        expected_profit=float(net) if net is not None else None,
        blockers=reasons,
    )


async def market(conn, key):
    scope = (
        (
            await conn.execute(
                sa.text("""
        SELECT cpv_prefix_4 cpv, nuts_code nuts, procedure_type, buyer_entity_id buyer,
               coalesce(notice_published_on, CURRENT_DATE) cutoff, refreshed_at
        FROM process_rollups WHERE process_id=:process
    """),
                key,
            )
        )
        .mappings()
        .first()
    )
    if not scope or not scope["cpv"]:
        return {"available": False}
    params = dict(key, **scope)
    stats = (
        (
            await conn.execute(
                sa.text("""
        WITH comparable AS (
            SELECT * FROM process_rollups r WHERE cpv_prefix_4=:cpv AND nuts_code=:nuts
            AND procedure_type=:procedure_type AND first_award_on<:cutoff
            AND first_award_on>=CAST(:cutoff AS date)-730 AND supplier_count=1 AND NOT cancelled
            AND process_id<>:process AND award_discount_ratio BETWEEN 0 AND 1
        )
        SELECT count(*) n,
            CASE WHEN count(*)>=5 THEN percentile_cont(ARRAY[0.25,0.5,0.75])
                WITHIN GROUP (ORDER BY award_discount_ratio*100) END discounts
        FROM comparable
    """),
                params,
            )
        )
        .mappings()
        .one()
    )
    partners = (
        (
            await conn.execute(
                sa.text("""
        SELECT e.id, e.canonical_name AS name, count(DISTINCT r.process_id) AS wins,
            count(DISTINCT r.process_id) FILTER (WHERE r.nuts_code=:nuts) AS local_wins,
            count(DISTINCT r.process_id) FILTER (WHERE r.buyer_entity_id=:buyer) AS buyer_wins,
            (array_agg(r.process_id ORDER BY r.first_award_on DESC))[1] AS example
        FROM process_rollups r CROSS JOIN LATERAL unnest(r.supplier_entity_ids) u(id)
        JOIN entities e ON e.id=u.id AND e.entity_type='COMPANY'
        WHERE r.cpv_prefix_4=:cpv AND r.first_award_on<:cutoff AND r.first_award_on>=CAST(:cutoff AS date)-730
          AND NOT r.cancelled AND r.process_id<>:process
          AND NOT EXISTS (SELECT 1 FROM entity_identifiers i WHERE i.entity_id=e.id AND i.scheme='AFM'
              AND i.is_current AND i.value_normalized=:afm)
        GROUP BY e.id ORDER BY local_wins DESC,wins DESC,e.id LIMIT 15
    """),
                params,
            )
        )
        .mappings()
        .all()
    )
    field = await market_head_to_head(conn, cpv_prefix=scope["cpv"], nuts=scope["nuts"])
    units = await tender_unit_prices(conn, key["process"], lot=key.get("lot", "ALL"))
    return dict(
        available=True,
        scope=scope,
        prices=stats,
        partners=partners,
        field=field,
        units=units,
        unit_summary=unit_price_text(units),
    )


def concerns(plan, rows, terms, prediction=None, version=None, access=None):
    """Common safeguards for detail, journal, report and export."""
    issues = []
    if not plan:
        return ["Συμπληρώστε σενάριο κόστους και τιμής."]
    econ = plan["economics"]
    issues.extend(econ["blockers"])
    if version and plan.get("version") != version:
        issues.append("Ανανεώστε την τιμή με βάση τα ισχύοντα έγγραφα.")
    if econ["technical"] != technical(rows):
        issues.append("Ανανεώστε το σενάριο μετά τις αλλαγές κριτηρίων.")
    if plan.get("formula", "UNVERIFIED") == "UNVERIFIED":
        issues.append("Επιβεβαιώστε τον τρόπο βαθμολόγησης.")
    if econ.get("expected_profit") is not None and econ["expected_profit"] <= 0:
        issues.append(
            f"Η δική σας υπόθεση δίνει μη θετική απόδοση. Ελέγξτε κόστος και εναλλακτικές. Όριο κάλυψης {econ.get('break_even_pct')}%."
        )
    if (
        prediction
        and prediction.get("expected_profit") is not None
        and prediction["expected_profit"] <= 0
    ):
        issues.append("Η εκτιμώμενη απόδοση δεν καλύπτει το κόστος συμμετοχής.")
    borrowed = {t["partner_id"] for t in terms if t.get("partner_id")}
    if (
        borrowed
        or plan.get("partner")
        or plan.get("partner_id")
        or Decimal(plan.get("partner_cost") or 0)
    ):
        if (
            not plan.get("partner_id")
            or not plan.get("partner")
            or not plan.get("commitment")
        ):
            issues.append(
                "Τεκμηριώστε τη δέσμευση, την ταυτότητα και τη διαθεσιμότητα συνεργάτη."
            )
        if borrowed and borrowed != {plan.get("partner_id")}:
            issues.append("Ο συνεργάτης διαφέρει από τα τεκμήρια των όρων.")
        if (access or {}).get("JOINT") != "CONFIRMED":
            issues.append("Επιβεβαιώστε ότι επιτρέπεται η στήριξη σε συνεργάτη.")
    return issues


def alternatives(rows):
    plans = [(r["seq"], r["payload"]) for r in rows if r["kind"] == "SCENARIO"]
    if not plans:
        return []
    last = plans[-1][1]
    result = []
    for seq, p in plans:
        ec = p["economics"]
        if p.get("version") != last.get("version") or ec["technical"] != technical(
            rows
        ):
            continue
        result.append(
            dict(
                seq=seq,
                partner=p.get("partner"),
                hours=p.get("hours"),
                offer=p["offer_net"],
                assumed=ec.get("expected_profit"),
                per_hour=ec.get("expected_per_hour"),
                combined_score=ec.get("combined_score"),
                issues=p.get("assessment", {}).get("issues", []),
            )
        )
    return sorted(
        result,
        key=lambda p: (bool(p["issues"]), p["per_hour"] is None, -(p["per_hour"] or 0)),
    )
