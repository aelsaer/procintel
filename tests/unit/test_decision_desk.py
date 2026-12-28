from services.analytics.bid_scenarios import Scenario, calculate, technical


def test_scenario_costs_and_weights():
    plan = Scenario(
        kind="SCENARIO",
        budget_net=100,
        offer_net=90,
        delivery_cost=65,
        partner_cost=5,
        prep_cost=4,
        assumed_win_pct=30,
        source="quote",
    )
    terms = [
        dict(kind="CRITERION", payload=dict(title="A", weight=75, score=80, minimum=70))
    ]
    assert technical(terms)["score"] is None
    terms.append(
        dict(kind="CRITERION", payload=dict(title="B", weight=25, score=60, minimum=70))
    )
    result = calculate(plan, terms)
    assert result["expected_profit"] == 2 and result["break_even_pct"] == 20
    assert result["technical"]["score"] == 75
    assert result["blockers"] == ["B"]
    assert (
        calculate(plan.model_copy(update={"delivery_cost": 100}), terms)[
            "break_even_pct"
        ]
        is None
    )


def synthetic(n=100, reverse=False):
    from datetime import datetime, timedelta, timezone

    history = []
    for i in range(n):
        start = datetime(2020, 1, 1, tzinfo=timezone.utc) + timedelta(days=i)
        won = bool(i % 2) != (reverse and i >= 70)
        plan = dict(
            offer_net="80",
            prep_cost=5,
            economics=dict(
                profit=30, technical={"score": None}, discount_pct=20 if i % 2 else 1
            ),
        )
        for hour, (kind, payload) in enumerate(
            [
                ("SCENARIO", plan),
                (
                    "SUBMISSION",
                    dict(
                        price_net="80.00",
                        submitted_at=(start + timedelta(hours=1)).isoformat(),
                    ),
                ),
                ("OUTCOME", dict(result="WON" if won else "LOST")),
            ]
        ):
            history.append(
                dict(
                    process_id=i,
                    lot="a",
                    kind=kind,
                    recorded_at=start + timedelta(hours=hour),
                    payload=payload,
                )
            )
    return history


def test_forecast_validation_and_abstention():
    from services.analytics.win_forecast import forecast

    history = synthetic()
    plan = history[-3]["payload"]
    assert forecast([], None, plan)["probability_pct"] is None
    good = forecast(history, None, plan)
    assert good["status"] == "VALIDATED" and good["brier"] < good["baseline"]
    assert good["training"] == 70 and good["holdout"] == 30
    assert (
        forecast(synthetic(reverse=True), None, plan)["status"] == "FAILED_VALIDATION"
    )
    assert forecast(synthetic(40), None, plan)["status"] == "INSUFFICIENT_HISTORY"


def test_forecast_excludes_late_backfill_future_labels_siblings_and_unrelated_quotes():
    from services.analytics.win_forecast import forecast

    history = synthetic()
    history[0]["recorded_at"] = history[2]["recorded_at"]
    history[4]["payload"]["price_net"] = "71"
    history[8]["payload"]["result"] = "CANCELLED"
    history[11]["recorded_at"] = history[-1]["recorded_at"]
    result = forecast(history, 4)
    assert result["lots"] == 96
    assert result["training"] + result["holdout"] == 95
    siblings = [dict(r, lot="b") for r in history]
    assert forecast(history + siblings, 4)["processes"] == 96


def test_preflight_invalidates_approval_on_revision():
    from datetime import datetime, timedelta, timezone
    from io import BytesIO
    from zipfile import ZipFile
    from services.product.submission import REQUIRED, inspect_package, review_zip

    now = datetime.now(timezone.utc)
    section = dict(
        id="s",
        requirement_id="r",
        title="Response",
        body="Complete.",
        status="APPROVED",
        citations=[{"excerpt": "Clause"}],
        updated_at=now,
        current_version=1,
    )
    rows = [
        dict(
            kind="SCENARIO",
            seq=1,
            payload=dict(
                offer_net=90, economics=dict(blockers=[], technical=technical([]))
            ),
        )
    ]
    args = dict(
        key=dict(afm="123456789", process="p", lot="a"),
        workspace={"decision": "BID"},
        rows=rows,
        terms=[
            dict(
                mandatory=True,
                term="t",
                id="r",
                proof=4,
                status="MET",
                title="Certificate",
            )
        ],
        sections=[section],
        tender=dict(deadline=now + timedelta(days=2)),
        closed=False,
        now=now,
    )
    report = inspect_package(**args)
    assert not report["ready"] and not report["blockers"]
    for key in REQUIRED:
        rows.append(
            dict(
                kind="CONTROL",
                actor_id="a",
                recorded_at=now,
                payload=dict(
                    check=key, status="CONFIRMED", revision=report["revision"]
                ),
            )
        )
    ready = inspect_package(**args)
    assert ready["ready"]
    with ZipFile(BytesIO(review_zip(ready, [section]))) as archive:
        assert "internal-review.json" in archive.namelist()
        assert (
            "word/document.xml"
            in ZipFile(BytesIO(archive.read("proposal.docx"))).namelist()
        )
    section["current_version"] += 1
    assert len(inspect_package(**args)["pending"]) == len(REQUIRED)
    section["body"] = "TODO"
    assert inspect_package(**args)["blockers"]


def test_role_counts_deduplicate_signatures_and_skip_candidate_roles():
    from services.analytics.decision_network import role_counts

    edges = [
        dict(
            state="OFFICIAL",
            origin="signer:1",
            role="SIGNS",
            target=p,
            act=p,
            start="2024-01-01",
        )
        for p in ("p1", "p1", "p2", "p3")
    ]
    edges += [
        dict(
            state="OFFICIAL",
            origin=p,
            role="AWARDED",
            target=c,
            act=p,
            start="2024-01-01",
        )
        for p, c in [("p1", "a"), ("p2", "a"), ("p3", "b"), ("p4", "b")]
    ]
    edges.append(dict(state="CANDIDATE", origin="signer:1", role="SIGNS", target="p4"))
    assert role_counts(edges) == [
        dict(actor="signer:1", role="SIGNS", company="a", with_company=2, covered=3)
    ]
