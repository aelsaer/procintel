"""Lot-specific decision history. Only explicit submissions have outcomes."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

Money = Annotated[Decimal, Field(ge=0, max_digits=16, decimal_places=2)]
Price = Annotated[Decimal, Field(gt=0, max_digits=16, decimal_places=2)]
Text = Annotated[str, Field(min_length=1, max_length=500)]
Lot = Annotated[str, Field(min_length=1, max_length=80)]


class Entry(BaseModel):
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, allow_inf_nan=False
    )
    lot: Lot = "ALL"
    source: Text


class Submission(Entry):
    kind: Literal["SUBMISSION"]
    submitted_at: AwareDatetime
    price_net: Price
    prep_cost: Money
    hours: float = Field(gt=0, le=100000)
    partner: Text | None = None
    partner_id: UUID | None = None
    rationale: Text


class Outcome(Entry):
    kind: Literal["OUTCOME"]
    decided_at: AwareDatetime
    result: Literal["WON", "LOST", "REJECTED", "CANCELLED", "WITHDRAWN"]
    reason: Text
    winning_net: Price | None = None
    realised_profit: Decimal | None = Field(
        default=None, max_digits=16, decimal_places=2
    )

    @model_validator(mode="after")
    def profit_on_wins(self):
        if self.result != "WON" and self.realised_profit is not None:
            raise ValueError("Only wins can have delivery profit")
        return self


def latest(rows, kind):
    return next((r["payload"] for r in reversed(rows) if r["kind"] == kind), None)


def check_transition(entry, rows):
    now = datetime.now(timezone.utc)
    submission = latest(rows, "SUBMISSION")
    if isinstance(entry, Submission):
        if submission or entry.submitted_at > now:
            raise ValueError("Duplicate or future submission")
    if isinstance(entry, Outcome):
        if not submission or latest(rows, "OUTCOME"):
            raise ValueError("Expected one unresolved submission")
        if (
            not datetime.fromisoformat(submission["submitted_at"])
            <= entry.decided_at
            <= now
        ):
            raise ValueError("Invalid outcome date")


def portfolio(history):
    bids = {}
    for row in history:
        bids.setdefault((row["process_id"], row["lot"]), {})[row["kind"]] = row[
            "payload"
        ]
    submitted = [b for b in bids.values() if "SUBMISSION" in b]
    resolved = [
        b
        for b in submitted
        if b.get("OUTCOME", {}).get("result") in ("WON", "LOST", "REJECTED")
    ]
    wins = [b for b in resolved if b["OUTCOME"]["result"] == "WON"]
    rejects = [b for b in resolved if b["OUTCOME"]["result"] == "REJECTED"]
    hours = sum(b["SUBMISSION"]["hours"] for b in resolved)
    net = sum(Decimal(b["OUTCOME"]["realised_profit"] or 0) for b in wins) - sum(
        Decimal(b["SUBMISSION"]["prep_cost"]) for b in resolved
    )
    return dict(
        submitted=len(submitted),
        resolved=len(resolved),
        won=len(wins),
        rejected=len(rejects),
        win_pct=round(100 * len(wins) / len(resolved), 1) if resolved else None,
        profit_per_hour=round(float(net) / hours, 2)
        if hours and all(b["OUTCOME"]["realised_profit"] is not None for b in wins)
        else None,
    )


def against_the_odds(history, overrides):
    """The company's bids on tenders where it set aside a Skip on the odds
    (tender_marks OVERRIDE in force): how they turned out, to set against
    the newcomer odds it overrode. A mark for the whole tender covers its lots."""
    whole = {m["process_id"] for m in overrides if m["lot"] == "ALL"}
    pairs = {(m["process_id"], m["lot"]) for m in overrides}
    rows = [r for r in history if r["process_id"] in whole or (r["process_id"], r["lot"]) in pairs]
    return dict(portfolio(rows), overrides=len(pairs))


class Pursuit(Entry):
    kind: Literal["PURSUIT"]
    choice: Literal["BID", "NO_BID", "ABSTAIN", "REVIEW"]
    rationale: Text
    scenario: int | None = Field(None, gt=0)


class Correction(Entry):
    kind: Literal["CORRECTION"]
    replaces: int = Field(gt=0)
    rationale: Text
    replacement: Submission | Outcome


def corrected(history):
    """Preserve original entries for display. Resolve corrections only for downstream use."""
    rows = []
    positions = {}
    for row in history:
        if row["kind"] != "CORRECTION":
            if "seq" in row:
                positions[row["seq"]] = len(rows)
            rows.append(row)
        else:
            idx = positions.pop(row["payload"]["replaces"])
            before = rows[idx]
            change = row["payload"]["replacement"]
            if (
                change["kind"] != before["kind"]
                or row["lot"] != before["lot"]
                or row["process_id"] != before["process_id"]
            ):
                raise ValueError("Invalid correction")
            positions[row["seq"]] = idx
            rows[idx] = dict(
                row,
                kind=before["kind"],
                payload={**before["payload"], **change, "corrected": True},
            )
    return rows


def by_route(history):
    groups = {}
    for r in history:
        key = r["process_id"], r["lot"]
        if r["kind"] in ("PURSUIT", "SUBMISSION"):
            groups[key] = r["payload"].get("route") or "UNKNOWN"
    summary = []
    for route in sorted(set(groups.values())):
        records = [
            r for r in history if groups.get((r["process_id"], r["lot"])) == route
        ]
        choices = {
            (r["process_id"], r["lot"]): r["payload"]
            for r in records
            if r["kind"] == "PURSUIT"
        }
        total = len(choices)
        go = sum(
            p["assessment"]["action"] in ("GO", "GO_WITH_PARTNER")
            for p in choices.values()
        )
        summary.append(
            dict(
                route=route,
                **portfolio(records),
                reviewed=total,
                go_pct=round(go * 100 / total, 1) if total else None,
                abstained=sum(p["choice"] == "ABSTAIN" for p in choices.values()),
                skipped=sum(p["choice"] == "NO_BID" for p in choices.values()),
                pursued=sum(p["choice"] == "BID" for p in choices.values()),
            )
        )
    return summary
