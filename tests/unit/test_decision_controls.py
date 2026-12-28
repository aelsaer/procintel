from datetime import date
from decimal import Decimal
from services.analytics.bid_scenarios import calculate, concerns, Scenario
from services.analytics.decision_network import connections, patterns, role_counts
from services.product.proof import proof_problem
from services.product.outcomes import reconcile


def test_typed_turnover_years_and_threshold():
    term = dict(title="Κύκλος εργασιών €1M για 3 έτη", requirement_type="FINANCIAL")
    review = dict(minimum_eur=1, through_year=2025, basis="EACH")

    def year(value, period):
        return dict(
            category="TURNOVER",
            source=str(period),
            period_year=period,
            title="Audited",
            amount_eur=value,
            valid=True,
        )

    evidence = [year(900000, 2023), year(1100000, 2024), year(1000000, 2025)]
    assert proof_problem(term, review, evidence)
    assert not proof_problem(term, dict(review, basis="AVERAGE"), evidence)
    assert proof_problem(term, dict(review, basis="AVERAGE"), evidence[1:])
    assert proof_problem(
        term, dict(review, basis="AVERAGE", through_year=2026), evidence
    )
    assert proof_problem(term, review, [dict(valid=True, category="STAFF")])
    assert proof_problem(
        term, review, [dict(valid=True, category="GUARANTEE", amount_eur=1000000)]
    )


def test_requirements_do_not_accept_wrong_standard_or_expired_certificate():
    term = dict(title="ISO 9001", requirement_type="CERTIFICATE")
    cert = dict(category="CERTIFICATE", title="ISO 9001", valid=True)
    assert not proof_problem(term, {}, [cert])
    for change in (dict(title="ISO 27001"), dict(title="ISO 90010"), dict(valid=False)):
        assert proof_problem(term, {}, [{**cert, **change}])
    staff = dict(title="προσωπικό", requirement_type="TECHNICAL")
    assert proof_problem(
        staff,
        dict(hours=101),
        [dict(category="STAFF", valid=True, available_hours=100)],
    )


def test_sensitivity_and_weighted_price():
    plan = Scenario(
        kind="SCENARIO",
        formula="WEIGHTED",
        technical_weight=70,
        lowest_offer=80000,
        source="p. 7",
        delivery_cost=83000,
        other_cost=2000,
        budget_net=100000,
        offer_net=100000,
        partner_cost=0,
        prep_cost=3000,
        hours=50,
        available_hours=49,
        assumed_win_pct=15,
    )
    rows = [
        dict(
            kind="CRITERION",
            payload=dict(title="Test", weight=100, score=90, minimum=70),
        )
    ]
    result = calculate(plan, rows)
    assert result["expected_profit"] == -750 and result["expected_per_hour"] == -15
    assert result["combined_score"] == 87 and result["blockers"]
    issues = concerns(dict(plan.model_dump(mode="json"), economics=result), rows, [])
    assert any("20.0%" in issue for issue in issues)
    team = plan.model_copy(
        update=dict(
            delivery_cost=Decimal(73000),
            partner_cost=Decimal(14000),
            prep_cost=Decimal(2200),
            assumed_win_pct=30,
            available_hours=50,
        )
    )
    other = calculate(team, rows)
    assert other["expected_profit"] == 1100
    assert concerns(dict(team.model_dump(mode="json"), economics=other), rows, [])


def edge(src, role, dst, **params):
    return {
        "origin": src,
        "role": role,
        "target": dst,
        "state": "DOCUMENTED",
        "start": "2024-01-01",
        "source": "Minutes",
        "lot": "A",
        **params,
    }


def test_no_future_or_non_award_role_repetition():
    awards = [edge(pid, "AWARDED", "company", act=pid) for pid in ("a", "b")]

    def roles(**changes):
        return [
            edge("actor", "EVALUATES", pid, **dict({"act": pid}, **changes))
            for pid in ("a", "b")
        ]

    assert role_counts(awards + roles())[0]["with_company"] == 2
    for changes in (
        dict(start="2028-01-01"),
        dict(act=None),
        dict(lot="B"),
        dict(act="something-else"),
        dict(state="CANDIDATE"),
        dict(start=None),
        dict(end="2023-12-31"),
    ):
        assert not role_counts(awards + roles(**changes))
    assert not role_counts(awards + roles() + [edge("actor", "RECUSAL", "a", act="a")])


def test_control_chain_date_cycle_and_group_net():
    controls = [
        edge("owner", "CONTROLS", "holding"),
        edge("company:holding", "CONTROLS", "sub", end="2024-12-31"),
        edge("sub", "CONTROLS", "holding"),
        edge("owner", "CONTROLS", "wrong", state="CANDIDATE"),
    ]
    result = connections(controls, "2024-05-01")
    owner = next(r for r in result if r["subject"] == "owner")
    assert owner["companies"] == ["holding", "sub"] and len(owner["paths"]["sub"]) == 2
    day = date(2025, 1, 1).isoformat()
    assert not connections(controls, day)
    award = edge("p", "AWARDED", "sub", act="a", value_net=90)
    findings = patterns(controls + [award, award, dict(award, start=day, act="b")], day)
    group = next(r for r in findings if r["subject"] == "owner")
    assert group["net_eur"] == 90 and group["cases"] == 1


def test_loser_then_subcontractor_requires_same_winner_lot_and_chronology():
    award = edge("p", "AWARDED", "winner", act="a")
    lost = edge("loser", "LOST", "p", state="WORKSPACE")
    sub = edge(
        "loser",
        "SUBCONTRACTOR",
        "p",
        state="WORKSPACE",
        principal="winner",
        start="2024-02-01",
    )
    assert (
        patterns([award, lost, sub], "2025-01-01")[0]["kind"] == "LOST_THEN_SUBCONTRACT"
    )
    for change in (dict(lot="B"), dict(principal="other"), dict(start="2024-01-01")):
        assert not patterns([award, lost, dict(sub, **change)], "2025-01-01")
    assert reconcile([{"ours": False}], {"result": "LOST"}) == "UNKNOWN"
    assert reconcile([{"ours": True}], {"result": "REJECTED"}) == "CONFLICT"


def test_suggest_only_paired_weights_with_page_provenance():
    from services.product.tender_pages import score_hints

    page = dict(
        document_id="id",
        page_number=5,
        text="Τεχνική προσφορά 75% και οικονομική προσφορά 25%",
    )
    hints = score_hints([page])
    assert hints[0]["technical_weight"] == 75 and hints[0]["page"] == 5
    assert not score_hints(
        [dict(page, text="Τεχνική προσφορά 70% και οικονομική προσφορά 25%")]
    )
    assert not score_hints([dict(page, text="Τεχνική προσφορά 70% και φορολογία 30%")])


def test_pilot_uses_fixed_denominators_and_separates_unknown_links():
    import pytest
    from scripts.decision_pilot import Case, evaluate
    from pydantic import ValidationError

    row = dict(
        adam="test",
        lot="A",
        version="2",
        owner="reviewer",
        source="p. 7",
        route="DIRECT",
        eligible=True,
        published="2026-03-01T10:00:00+02:00",
        files=["annex"],
        terms=["iso", "staff"],
        verified_links=["good"],
        rejected_links=["bad"],
        products={
            "A": dict(
                seen="2026-03-01T08:02:00Z",
                alerted="2026-03-01T08:03:00Z",
                files=[],
                terms=["iso"],
                links=["bad", "other"],
                excluded=True,
            ),
            "B": None,
        },
    )
    case = Case.model_validate(row)
    report = evaluate([case])["products"]
    assert report["B"]["overall"]["mandatory"] == 2
    assert report["B"]["overall"]["median_alert_minutes"] is None
    own = report["A"]["overall"]
    assert own["false_links"] == own["unreviewed_links"] == own["false_exclusions"] == 1
    assert own["median_alert_minutes"] == 3
    with pytest.raises(ValueError):
        evaluate([case, case])
    with pytest.raises(ValidationError):
        Case.model_validate(dict(row, published="2027-01-01T01:00:00Z"))


def test_network_media_and_alternation_need_positive_links_and_real_losses():
    history = [
        edge("person:one", "CONTROLS", "issuer"),
        edge("person:one", "MEDIA_CONTROL", "media"),
        edge("ad", "AWARDED", "media", act="ad", cpv="7934", start="2024-06-01"),
    ]
    assert not patterns(history, "2024-12-01")
    for n, first in enumerate((True, False, True)):
        pid = f"proc{n}"
        winner, other = ("issuer", "other") if first else ("other", "issuer")
        history.extend(
            [
                edge(
                    pid,
                    "AWARDED",
                    winner,
                    act=pid,
                    cpv="1234",
                    procedure="OPEN",
                    start=f"2024-0{n + 1}-01",
                ),
                edge(other, "LOST", pid, state="WORKSPACE"),
            ]
        )
    result = {r["kind"] for r in patterns(history, "2024-12-01")}
    assert {"WINNER_CHANGES", "MEDIA_ADVERTISING_REVIEW"} <= result
    for e in history:
        if e["role"] == "LOST":
            e["role"] = "BIDDER"
        if e["role"] == "CONTROLS":
            e["state"] = "RETRACTED"
    assert not patterns(history, "2024-12-01")
