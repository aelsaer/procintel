"""On-demand prediction for one company's submitted lots.

Use only terms frozen by the server before submission. A later outcome can
enter a training fold only when it was already recorded at the fold boundary.
"""

from datetime import datetime
from decimal import Decimal
from collections import defaultdict

from .backtests.relationship_traces import fit_logistic, predict

MIN_PROCESSES = 60
VERSION = "company-logit-2"


def features(scenario):
    economics = scenario["economics"]
    score = economics["technical"]["score"]
    return [
        min(1, max(-1, economics["discount_pct"] / 50)),
        float(bool(scenario.get("partner"))),
        float(score is None),
        (score - 75) / 25 if score is not None else 0.0,
    ]


def examples(history, exclude, family=None):
    lots = defaultdict(dict)
    for row in history:
        if row["process_id"] == exclude:
            continue
        key = (row["process_id"], row["lot"])
        data = lots[key]
        if "SUBMISSION" not in data or row["kind"] == "OUTCOME":
            data[row["kind"]] = row
    records = []
    for (process, lot), rows in lots.items():
        if not {"SCENARIO", "SUBMISSION", "OUTCOME"} <= rows.keys():
            continue
        plan = rows["SCENARIO"]
        submission = rows["SUBMISSION"]["payload"]
        outcome = rows["OUTCOME"]
        result = outcome["payload"]["result"]
        if family and plan["payload"].get("family") == family:
            continue
        if outcome["payload"].get("reconciliation") in (
            "CONFLICT",
            "VERIFY_CONSORTIUM",
        ):
            continue
        if submission.get("corrected") or outcome["payload"].get("corrected"):
            continue
        if submission.get("scenario") and submission["scenario"] != plan.get("seq"):
            continue
        if result not in ("WON", "LOST", "REJECTED"):
            continue
        if plan["recorded_at"] >= datetime.fromisoformat(submission["submitted_at"]):
            continue
        if Decimal(plan["payload"]["offer_net"]) != Decimal(submission["price_net"]):
            continue
        if plan["payload"].get("partner") != submission.get("partner"):
            continue
        if plan["payload"].get("partner_id") != submission.get("partner_id"):
            continue
        records.append(
            dict(
                process=plan["payload"].get("family") or process,
                buyer=plan["payload"].get("buyer"),
                route=plan["payload"].get("route", "UNKNOWN"),
                net=outcome["payload"].get("realised_profit") if result == "WON" else 0,
                hours=submission.get("hours"),
                cost=submission.get("prep_cost"),
                rejected=result == "REJECTED",
                lot=lot,
                at=plan["recorded_at"],
                known=outcome["recorded_at"],
                x=features(plan["payload"]),
                won=result == "WON",
            )
        )
    return records


def forecast(history, process, scenario=None):
    records = examples(history, process, (scenario or {}).get("family"))
    groups = defaultdict(list)
    for row in records:
        groups[row["process"]].append(row)
    result = dict(
        version=VERSION,
        status="INSUFFICIENT_HISTORY",
        lots=len(records),
        processes=len(groups),
        minimum=MIN_PROCESSES,
        probability_pct=None,
    )
    if len(groups) < MIN_PROCESSES:
        return result
    ordered = sorted(groups, key=lambda p: min(r["at"] for r in groups[p]))
    boundary = min(r["at"] for r in groups[ordered[int(0.7 * len(groups))]])
    train, test = [], []
    for group in groups.values():
        if max(r["known"] for r in group) < boundary:
            train.extend(group)
        elif min(r["at"] for r in group) >= boundary:
            test.extend(group)
    result.update(training=len(train), holdout=len(test), boundary=boundary.isoformat())
    for portion, minimum, each in [(train, 40, 8), (test, 15, 3)]:
        if len({r["process"] for r in portion}) < minimum or any(
            len({r["process"] for r in portion if r["won"] == label}) < each
            for label in (True, False)
        ):
            return result

    def fit(sample):
        return fit_logistic([r["x"] for r in sample], [r["won"] for r in sample], l2=2)

    weights = fit(train)
    base = sum(r["won"] for r in train) / len(train)
    truth = [float(r["won"]) for r in test]
    predictions = [predict(weights, r["x"]) for r in test]
    brier = sum((p - y) ** 2 for p, y in zip(predictions, truth)) / len(test)
    baseline = sum((base - y) ** 2 for y in truth) / len(test)
    bias = (sum(predictions) - sum(truth)) / len(test)
    result.update(
        brier=round(brier, 5), baseline=round(baseline, 5), bias=round(bias, 5)
    )
    folds = []
    for decile in range(5, 9):
        cut = decile * len(ordered) // 10
        stop = (decile + 1) * len(ordered) // 10
        pivot = min(r["at"] for r in groups[ordered[cut]])
        before = [
            r for g in groups.values() if max(x["known"] for x in g) < pivot for r in g
        ]
        later = [r for k in ordered[cut:stop] for r in groups[k]]
        if len(before) < 30 or not later or len({r["won"] for r in before}) < 2:
            continue
        w = fit(before)
        prior = sum(r["won"] for r in before) / len(before)
        folds.append(
            dict(
                cutoff=pivot.isoformat(),
                n=len(later),
                brier=round(
                    sum((predict(w, r["x"]) - r["won"]) ** 2 for r in later)
                    / len(later),
                    5,
                ),
                baseline=round(
                    sum((prior - r["won"]) ** 2 for r in later) / len(later), 5
                ),
            )
        )
    result.update(windows=folds, **diagnostics(train, test, predictions))
    if (
        brier >= baseline
        or abs(bias) > 0.10
        or len(folds) < 2
        or sum(f["brier"] >= f["baseline"] for f in folds) > len(folds) / 2
    ):
        return dict(result, status="FAILED_VALIDATION")
    if scenario is None:
        return dict(result, status="NEEDS_SCENARIO")
    if scenario.get("buyer") and not any(
        r["buyer"] == scenario["buyer"] for r in records
    ):
        new = result["new_buyers"]
        if new["n"] < 15 or new["brier"] >= baseline or abs(new["bias"]) > 0.1:
            return dict(result, status="NEW_BUYER_UNVALIDATED")
    x = features(scenario)
    # Avoid extrapolation outside the recorded discount and technical ranges.
    if any(
        v < min(r["x"][i] for r in records) or v > max(r["x"][i] for r in records)
        for i, v in enumerate(x)
    ):
        return dict(result, status="OUT_OF_RANGE")
    p = predict(fit(records), x)
    net = p * scenario["economics"]["profit"] - float(scenario["prep_cost"])
    return dict(
        result,
        status="VALIDATED",
        probability_pct=round(100 * p, 1),
        expected_profit=round(net, 2),
    )


def diagnostics(train, test, predictions):
    """Report out-of-time calibration and observed economics on resolved bids only."""
    from math import sqrt

    seen = {r["buyer"] for r in train if r["buyer"]}
    pairs = list(zip(test, predictions))

    def metrics(subset):
        n = len(subset)
        if not n:
            return dict(n=0, brier=None, bias=None)
        rate = sum(r["won"] for r, _ in subset) / n
        mean = sum(p for _, p in subset) / n
        # Wilson interval for the observed win rate in this band, never individual odds.
        z = 1.96
        width = z * sqrt(rate * (1 - rate) / n + z * z / (4 * n * n))
        interval = [
            round((rate + z * z / (2 * n) + sign * width) / (1 + z * z / n), 4)
            for sign in (-1, 1)
        ]
        return dict(
            n=n,
            observed=round(rate, 4),
            mean=round(mean, 4),
            observed_interval=interval,
            brier=round(sum((p - r["won"]) ** 2 for r, p in subset) / n, 5),
            bias=round(mean - rate, 5),
        )

    bands = [
        dict(
            lower=i / 5,
            **metrics([(r, p) for r, p in pairs if min(4, int(p * 5)) == i]),
        )
        for i in range(5)
    ]
    routes = {
        route: metrics([(r, p) for r, p in pairs if r["route"] == route])
        for route in sorted({r["route"] for r in test})
    }
    complete = [
        (r, p)
        for r, p in pairs
        if r["hours"] and r["net"] is not None and r["cost"] is not None
    ]
    budget = sum(r["hours"] for r, _ in complete) / 2

    def select(data):
        hours = net = won = rejected = 0
        for r, p in data:
            if hours + r["hours"] > budget:
                continue
            hours += r["hours"]
            net += float(r["net"]) - float(r["cost"])
            won += int(r["won"])
            rejected += int(r["rejected"])
        return dict(
            hours=hours,
            net=round(net, 2),
            wins=won,
            rejected=rejected,
            per_hour=round(net / hours, 2) if hours else None,
        )

    comparison = dict(
        eligible=len(complete),
        hour_limit=budget,
        chronological=select(sorted(complete, key=lambda v: v[0]["at"])),
        ranked=select(sorted(complete, key=lambda v: -v[1])),
    )
    return dict(
        calibration=bands,
        routes=routes,
        hour_comparison=comparison,
        new_buyers=metrics(
            [(r, p) for r, p in pairs if r["buyer"] and r["buyer"] not in seen]
        ),
    )
