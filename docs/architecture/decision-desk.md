# ProcIntel decision desk

## Local pilot

On an isolated PostGIS database apply the tracked migrations with
`./db/run_migrations.sh`. Version 77 changes lead labels and discards the old
recommendation cache. Version 78 adds the journal. Version 79 invalidates
affected cached decisions on checklist, profile, deadline and reading changes.
Run the normal scoring cycle to refill the opportunity list. Use matching
versions of the API, worker and web app.

Set the company's ΑΦΜ in its profile. Open a process, choose **Προσφορά**,
create its workspace and find **Απόφαση ανά τμήμα**. The desk is available to
owners, admins, analysts and bid managers. Select a lot from the latest
notice. Reserve `ALL` for an undivided offer. If the official IDs are
unavailable the desk supports provisional labels and flags unresolved scope.
The opportunity list shows process-level screening. Run
**Υπολογισμός απόφασης τμήματος** for the selected lot. Its report,
PDF, verdict endpoint and assistant report accept the same lot identifier.
A completed lot leaves the others open. A completion with no lot allocation
requires review. Use one representation of a bid in the outcome journal.

## Finding and saving a decision

Use **Για αξιολόγηση** for the review queue, which includes pending cases. The
sort by value groups net, gross and unspecified tax bases separately, then
groups by currency. The shortlist and process use the same effective notice
ordering. A lot amount with no stated tax basis needs a manual check against
the published terms before entering its net budget.

From **Σύνοψη** use **Επιλογή τμήματος** on a multi-lot process. The top four
buttons update the whole tender immediately. Under **Απόφαση ανά τμήμα**, an
official selection opens immediately. Apply a provisional name with
**Άνοιγμα τμήματος**. Changes are blocked while that field differs from the
active scope. The four shortcuts lead to requirements, cost, the lot decision
and file review. The final checklist links to the relevant controls.

The URL records the tab and lot. Drafts remain in page memory for each lot
and section while you work on the same tender. Saving one entry clears only
that form. Save drafts before leaving or reloading. The time shown in the
workspace uses Europe/Athens, even on a computer set to another time zone.

Open **Δίκτυο φορέα** on a tender or buyer to investigate without opening a
bid. The buyer view spans categories. The tender view focuses on the same
buyer and CPV plus advertising. Each graph covers up to 100 procedures and
indicates when sampled. Filter evidence by name, ΑΦΜ, role, verification or
date. Review the timeline and source before interpreting a connection.
The graph does not contribute to win probabilities.

To add a relationship, use **Καταχώριση σχέσης με πηγή** inside a workspace.
Select an existing person using the cited record, find a company by name or
ΑΦΜ, or create a separate person if identity is unresolved. The interface
assigns an identifier to each new person. Select the relevant procurement
act and record the source and page. A candidate remains unconfirmed.

## The eight steps

1. **Screen.** Watch covers early leads. Check invitation also covers a
   published direct award without a confirmed invitation. Enter the source in
   **Δικαίωμα συμμετοχής**. Framework membership, invitation and joint
   participation are separate checks. They expire with the applicable notice
   version. A missing scenario, unsupported partner or pending attachment
   review prevents an unconditional Go. Assign a dated follow-up to yourself
   from the assessment. It appears in workspace tasks.
2. **Track.** Enter the receipt, submission time, price excluding VAT,
   preparation cost, hours, partner and rationale. Record the decision date,
   source, outcome and reason once resolved. One submission and one outcome
   are allowed per workspace, ΑΦΜ, process and lot. Save the pursuit
   decision including abstention, reason and chosen scenario. An earlier
   alternative gets a new assessment when selected. The original remains.
   Corrections append a reason, source and replacement. The company dashboard
   resolves these references. Official winner evidence is checked against the
   selected lot and ΑΦΜ. Missing awards never prove losses. Win rate uses
   wins divided by wins, losses and rejections. Net profit per preparation
   hour subtracts preparation costs for resolved bids and requires actual
   delivery profit on every win.
3. **Prove eligibility.** Register a capability with a dated source, value and
   expiry. A matching category, title, partner and financial year replaces
   prior proof. Cite a clause and select the proposed evidence numbers after
   checking the documents. Enter the required number of years, end year,
   threshold and basis for turnover. Include completed dates and roles for
   reference projects and required hours for staffing. Renewal, expiry,
   document change or a new notice can reopen the check. Numeric and text
   rules cover explicit formats. A reviewer still confirms legal applicability,
   source authenticity, scope and completeness.
4. **Investigate.** Load **Δίκτυο φορέα** and follow a node to its sources.
   The view uses up to 100 procedures, 300 signatures and 500 participation
   rows. The sample includes the buyer's category and advertising CPV4
   7934 for cross-sector review. Signatures require an ΑΔΑ join. Registry
   snapshots are restricted to observations on or before the investigation
   date. Manual facts entered later can describe earlier periods. A shared spelling never creates a personal identity.
   For a reviewed link reuse a stable, documented person or signer ID and
   give the source and dates. Use `RETRACTED` with the same ID, target, role
   start date, act and lot to retract it. Use `company:<uuid>` for a corporate
   subject. Control follows dated explicit edges with a cycle guard and
   source per step. Ownership alone creates no control path. Repeated roles
   require the same award action and lot, effective dates and no recusal.
   Group values include single-supplier EUR net awards where allocation is
   known. Groups can overlap. Export the path and evidence as private JSON.
5. **Compare.** The market uses CPV4 and, where available, the work region.
   Head-to-head comparisons use the existing bidder-list extraction and
   single-winner rules. Workspace observations remain private. Partners
   are candidates based on related wins. Link evidence of fit separately.
   Discount quartiles require five comparable single-supplier procedures in
   two years in the same region and procedure type. Review tax, volume,
   dates, specifications and delivery terms for unit prices. Normalize
   technical scores to 100, enter the published weights and thresholds, and
   save the final scenario before submitting. The desk suggests paired
   weights from current attachment pages. Confirm the published formula.
   WEIGHTED combines technical points with 100 times the lowest price
   divided by the offered price, capped at 100. PRICE_ONLY uses price.
   Other methods stay UNVERIFIED. Enter guaranteed capacity, financing
   costs and estimated hours. Break-even probability equals preparation
   cost divided by contribution after delivery, partner and other costs.
   Assumed odds drive sensitivity analysis. A nonpositive result prompts
   review. Mark explicit losses separately from mere participation.
   For a later subcontract select the winner, lot, date and source.
6. **Compare events.** Enter a sourced public event and select the supplier.
   Windows are half-open, split at the event date. Other buyers in the same
   CPV4 and work region provide context. Dependence uses observed allocated
   public revenue for that CPV across regions. Unallocated values stay
   unknown. A relative change requires complete windows and at least ten
   procedures per cell with 80% identification and valuation coverage.
   A separate comparison uses the same procedure, shared quarters and
   award values between half and twice the reference amount. This restriction
   still leaves possible confounders. Record market shocks and other
   explanations. Timing cannot establish motive.
7. **Estimate.** Only server-recorded pre-submission scenarios matching the
   actual price and partner qualify. The model uses discount, partner presence
   and estimated technical performance. It excludes the current process,
   political context, personal connections, cancellations and withdrawals.
   The initial policy requires 60 distinct processes. The last 30% by first
   scenario time form the holdout. Training excludes results still unknown at
   the split. Related lots stay together. The minimums are 40 training and
   15 validation processes, with at least eight and three processes of each
   class respectively. Holdout Brier loss must beat a constant training win
   rate and absolute mean probability bias must be at most ten percentage
   points. Predictions outside the historical feature ranges are suppressed.
   Supply a common family code for related process IDs. Corrections, late
   scenarios and known reconciliation conflicts stay out of training. The
   report includes rolling windows, calibration by band, unseen-buyer checks
   and a retrospective comparison with a common preparation-hour limit.
   The observed win-rate intervals describe groups. The ranking comparison
   uses resolved bids only. Outcomes on skipped opportunities remain unknown.
   The passed model is refit on available history. These are pilot safeguards.
   Validate calibration and commercial lift prospectively on real outcomes.
8. **Prepare.** Set the workspace decision to BID before drafting.
   Resolve placeholders and cite the original document and page for each
   requirement. Approve the current version. Assign each proposal section
   to its lot and review each source attachment. Confirm the checked net
   price against the selected offer. Confirm terms, annexes, signatures, ΕΕΕΣ, clarifications
   and price against the same revision. Editing an answer requires review
   again. A deadline, evidence, pricing or version conflict blocks release.
   The internal ZIP contains a DOCX working copy and a review manifest.
   It contains private metadata. Keep it internal. Assemble originals,
   verify signatures and submit through the official platform separately.

## API and verification

The authenticated routes under `/v1/decisions/{process_id}` support reading
and recording entries, with `/assessment`, `/market`, `/network`,
`/events/{seq}`, `/preflight` and `/review.zip`. Use the OpenAPI schemas for
the typed command variants. Workspace and ΑΦΜ come from the server. Row-level
security also scopes the restricted database role by tenant.

Run `pytest tests/unit tests/contract` and the isolated integration tests,
especially `tests/integration/test_decision_desk.py`. The latter creates
disposable entities and records. Never point it at serving data. The browser
test `apps/web/e2e/decision-desk.spec.ts` needs a disposable process ID in
`PROCINTEL_TEST_DECISION_PROCESS`, a workspace profile with an ΑΦΜ and local
test authentication. It writes a new scenario and a sample role.

## Importing receipts and correcting history

Use a private JSON file in the selected lot's **Πηγές και επαλήθευση**
panel. The API accepts up to 200 entries per request at
`POST /v1/decisions/{process_id}/history`. Send records in chronological
order. A duplicate or invalid transition rolls back the batch. The browser
accepts one lot at a time. This example illustrates the format with invented
IDs and amounts.

```json
[
  {
    "kind":"SUBMISSION", "lot":"2", "source":"receipt-123",
    "submitted_at":"2026-02-11T08:30:00+02:00", "price_net":"10500",
    "hours":10, "prep_cost":"300", "rationale":"Meets the confirmed conditions"
  },
  {
    "kind":"OUTCOME", "lot":"2", "source":"minutes-456",
    "decided_at":"2026-03-16T13:00:00+02:00", "result":"LOST",
    "winning_net":"10200", "reason":"Price"
  }
]
```

For a correction, enter the current journal number in the correction form.
Paste a single corrected object with the same kind and lot. Include the
replacement record's source and explain the correction with its own source.
Another correction references the new correction number. Historical receipts
improve accounting. They cannot reconstruct a missing pre-submission snapshot.

## Owner and product comparison

Use `scripts/decision_pilot.py` on a private UTF-8 JSON array of cases. Keep
the roster identical and include missed versions. A null product means the
tool missed that version. A missing alert is distinct from a missing notice.
A missing link review stays unknown. Only an independently rejected link
counts as a false match. The script reports matched totals by route and
overall. Its output omits owners and sources. Keep personal records out of
source control.

```json
[
  {
    "adam":"SAMPLE-001", "lot":"2", "version":"correction-1",
    "owner":"reviewer-1", "source":"review-note-1", "route":"OPEN",
    "published":"2026-02-03T08:00:00+02:00",
    "files":["notice","annex"], "terms":["certificate","experience"],
    "eligible":true, "verified_links":["control-1"], "rejected_links":["name-only"],
    "products":{
      "ProcIntel":{
        "seen":"2026-02-03T08:15:00+02:00", "alerted":"2026-02-03T08:24:00+02:00",
        "files":["notice","annex"], "terms":["certificate"],
        "links":["control-1"], "excluded":false, "review_minutes":18
      },
      "comparison":null
    }
  }
]
```

```bash
.venv/bin/python scripts/decision_pilot.py /private/path/cohort.json
```

Use a reviewed set of at least 20 real lots spanning direct invitations,
competitive procedures, framework calls, amendments and annex-only items.
Use the publication timestamp of each version and record only measured
arrival times. The expected files, terms and relationship labels come
from an independent source review. No vendor benchmark has been run here.
