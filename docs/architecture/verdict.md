# Bid or skip: the verdict

Open tenders can receive **Go**, **Go with partner**, **Consider** or **Skip**.
A funding request can receive **Watch** or **Check invitation**. Skip still
applies to disqualified opportunities. See [the decision desk](decision-desk.md)
for the company evidence, per-lot pricing and independent forecast checks.

| Part | Where |
|---|---|
| Rules, wording, the five answers | `services/product/verdict.py` (pure) |
| Facts for one tender and workspace; stored list verdicts | `services/product/tender_decision.py` |
| Market facts as of the tender's date | `services/analytics/bid_signals.py` |
| Newcomer odds and their calibration | `services/analytics/odds.py`; the calibration in use is the latest `odds` row of `analytics_calibrations` ([measured-figures.md](measured-figures.md)), `odds_calibration.json` until the first one |
| Backtest and calibration run | `services/analytics/backtests/odds.py`, monthly in the nightly cycle; by hand `scripts/backtest_bid_signals.py` |
| API | `GET /v1/bid-reports/{id}/verdict` (not metered), `verdict` in the bid report, `verdict*` in `/v1/intelligence/opportunities` |
| Screen | `apps/web/src/components/tender-verdict.tsx`: top of the tender page, the report, and the list |

## Applying a market rule to a company

The API checks the effective notice, source lots, scoped evidence, access
and selected scenario after the initial market rule. A partner gap can
produce a conditional suggestion in the rule engine. The API returns
Consider while required partner evidence is outstanding. An announced
direct procedure can return Check invitation. The assistant and the list
use the effective notice on read and downgrade stale positive results.
A new score refreshes the cache. Use the lot report for a specific offer.

## The rules

The first applicable market rule proposes an action. Every positive path passes the same deadline, evidence, profile and partner checks. `decided_by` names the deciding rule.

| Verdict | When |
|---|---|
| Skip | deadline passed; cancelled; already awarded |
| Skip | not the profile's field; below its minimum amount; a missing legal or eligibility condition, which a partner cannot cover |
| Skip | even if won, what the company keeps is less than its offer costs (`COSTS_MORE_THAN_IT_EARNS`; only with cost and margin in the profile, not for direct awards) |
| Consider | the latest notice says the deadline passed but another current notice is still open |
| Skip | a call-off under a framework agreement, by its title (`FRAMEWORK_CALL_OFF`): only the agreement's members can get it. Direct awards and unannounced requests only |
| Go | a direct award that repeats the buyer's earlier contract with the company itself (`YOUR_REPEAT`) |
| Skip / Consider | a direct award that repeats the buyer's earlier contract with another company (`CURRENT_SUPPLIER`, which is named): Skip when newcomers got fewer than 8% of such repeats in its CPV division, Consider below 20%, no effect from 20% on. See [Repeats and call-offs](#repeats-and-call-offs) |
| Go | the company is the buyer's latest supplier of comparable work (`YOUR_BUYER`) |
| Consider | too little to compare with: `NO_HISTORY`, certainty low |
| **Skip** | newcomers win fewer than 8% of tenders that looked like this one. `SAME_WINNER` when the buyer gave something comparable to one company alone three or more times in a row (it is named), otherwise `CLOSED_TO_NEWCOMERS`. Consider instead (`KNOWN_TO_BUYER`) when the buyer has already given the company work and no other company has such a streak, and (`FIRST_PURCHASE`, low certainty) when the buyer has awarded nothing of this kind (same first four CPV digits) in the period: nobody holds the work, and newcomers won about half of such tenders |
| Skip | it would not pay back the offer even if the company won as often as all newcomers together (`NOT_WORTH_COST`) |
| Check invitation | Likely direct award or an early repeat. Verify that the buyer has invited the company |
| Watch | Funding request without a published call |
| Consider | newcomers win 8–20% |
| Consider | fewer than 5 days left; another missing requirement; a profile without CPV codes or keywords |
| Go with partner | above the profile's maximum amount; a missing financial, technical or certificate requirement (Law 4412/2016, art. 78); outside the profile's regions |
| Consider | Missing deadline, empty checklist or unreviewed mandatory terms |
| Go | Open, sufficient time, company matches and all mandatory terms have current evidence |

**Where the requirements come from.** The workspace checklist and the AI
reading are combined by title, document and page. The field extractor is a
fallback. A reviewer links evidence to each mandatory term. A model claim
with a missing quote and a manually marked status without proof both need
review.

"The profile's field" uses the same matching as the opportunity list and alerts
(`rule_matches` and `field_cpv_codes` in `services/alerts/evaluate.py`): a CPV
code of the profile, or one of its words in the title. A tender whose codes span
four or more CPV divisions (the first two digits) is a list of everything it may
buy: a budget request such as "ΠΡΩΤΟΓΕΝΕΣ ΑΙΤΗΜΑ ΔΑΠΑΝΩΝ 2027" with 40–200 codes,
a year's running costs, a festival. For those, only the main codes count (the
one code each record marks as main) and the codes in the same CPV group (first
three digits) as a main code. A title word still counts. Checked on the open
tenders of 18 Dec 2026 with six sample profiles: 0–31 per profile dropped out,
nearly all budget requests, research-project spending lists and event spending;
a stationery tender (copy paper) and an electrical call (heating works) stayed in
because of the group rule.

## The company itself

The profile can hold the company's ΑΦΜ (`business_profiles.company_afm`,
migration 71). It is looked up in `entity_identifiers` each time, so merging or
splitting company records never leaves a stale link. With it:

- the repeat and incumbent rules (`YOUR_REPEAT` and `YOUR_BUYER`) account
  for the company's history with this buyer. Timing and eligibility checks
  still apply. A request without an announcement remains a lead.
- "Can I win?" says how many awards the buyer has given it and when the last
  was, and a buyer closed to newcomers becomes Consider (`KNOWN_TO_BUYER`);
- "Who will I face?" leaves the company out of its rivals and says how often
  it won comparable tenders itself;
- the direct-award list shows its own renewals first.

The save form and `PUT /v1/business-profile` keep the saved ΑΦΜ when it is left
out, clear it with null, reject an invalid check digit, and return
`company_records`, the records that carry it.

## Repeats and call-offs

Many direct awards are for something the buyer already has: support for its
software, a licence, a yearly maintenance. When a request's title closely
matches a contract the same buyer signed in the 400 days before (word overlap
of 0.6 or more, `services/analytics/repeat_purchase.py`), it is a repeat.
Measured on requests of 1 July – 15 August 2026 that ended in a direct award
(`services/analytics/backtests/repeat_purchase.py`, measured again every week):

| | Repeats | Earlier supplier got it | A supplier new to the buyer got it | New supplier, non-repeats |
|---|---|---|---|---|
| All fields | 4,585 of 17,340 (26%) | 51% | 13% | 37% |
| IT services (CPV 72) | 102 of 523 (20%) | 79% | 11% | 44% |
| Medical supplies (CPV 33) | 1,395 of 3,688 | 46% | 3% | 6% |
| Construction (CPV 45) | 265 of 1,231 | 38% | 25% | 42% |

So a repeat cuts a newcomer's chance to about a third of what it is otherwise.
The division's numbers are used when it has 40 or more measured repeats, all
fields' otherwise. Tightening the overlap to 0.8 raises "earlier supplier got
it" for CPV 72 to 84% but finds half as many; loosening it to 0.4 finds 40%
more at 72%.

A call-off under a framework agreement ("ΣΥΜΦΩΝΙΑ ΠΛΑΙΣΙΟ 01/26", "Σ-Π 4/22",
"3η Εκτελεστική Σύμβαση") goes only to the agreement's members. Titles that
set up a new agreement (σύναψη, διαγωνισμός, διακήρυξη) or merely say "στο
πλαίσιο" are not call-offs. Only 22 of the period's requests were call-offs.

Limits: a generic title ("Αίτημα ανάληψης υποχρέωσης") hides a repeat; a
renewal of a contract signed before the loaded history (July 2025) is missed;
licences sold by several resellers (Microsoft, Autodesk) are repeats in the
numbers but are open to any reseller, which the share of new suppliers already
reflects.

## Is it worth the cost?

With what one offer costs and the share of a contract the company keeps (both
in the profile, both optional), the sixth answer turns the odds into money:

- the price is the budget without VAT (or the budget over 1.24 when only the
  amount with VAT is known), less the winners' usual discount (P-01 median);
- what the company keeps if it wins is that price times its margin;
- it must win at least 1 in (kept ÷ cost) such tenders to cover its offers;
- newcomers as a group win the calibrated share. Since that is all newcomers
  together, it is an upper limit for any one of them: "not worth it even in the
  best case" is a safe Skip; a positive result says "if you are among the
  strongest", never "you will earn".

A direct award needs little more than a price, so its cost is not judged; the
answer only says what the contract would leave.

## The odds

"Newcomer" means a company with no earlier award from this buyer. Two rates are
averaged: newcomers' share of the comparison group (W-03) and of everything this
buyer awarded (B-07). The average drops when the buyer gave its comparable
awards to the same company the last 2, 3 or 4 times (× 0.8, 0.5, 0.35). "Times"
are award dates: one decision recorded as six awards on one day counts once, and
a day shared with another winner ends the run. Awards where the buyer is entered
as its own supplier (378 of 170,000) are ignored.

Tenders are compared with tenders and direct awards with direct awards. About
84% of awards are direct, and mixing them in made the estimate worse: on the
same 500 December tenders, separating them moved newcomer wins from 40% to 43%
where the verdict was Go, and from 13% (4 of 30) to 0 of 53 where it was not.

The average is a score, not a chance. With a few months of awards loaded, old
suppliers still look new. The odds calibration maps score bands to what
happened to past tenders with the same depth of history. Half of the sample
sets the bands and the other half checks them; both are stored, with how the
verdict itself did on the sample (newcomer wins where it said Go, Consider,
Skip). The help page shows both ([measured-figures.md](measured-figures.md)).

A buyer awarding this kind of work for the first time (no award with the same
first four CPV digits in the period, so no W-01 incumbent) has nobody to keep
it. On 5,000 awards of July to December 2026, newcomers won 52-57% of those and
13-18% of the rest, and knowing which kind a tender is ranked tenders better
than the score alone (check-half AUC 0.788 → 0.815 for tenders, 0.755 → 0.775
for direct awards). So since 22 December the calibration has two more sets of
bands, `first_purchase_bands` and `bought_before_bands`, when the fit half holds
at least 60 first purchases; `bands` still covers every tender, for older
calibrations and older code. `Odds.first_purchase` says which set answered.

The buyer–supplier "relationship traces" (how much of the usual supplier's work
comes from this buyer, single-offer tenders, amendments upward, cancellations
and so on) were measured the same way and add nothing once this is known
(services/analytics/relationship_traces.py and its backtest; HANDOFF, 22 December).

A calibration made on less than a year of history is valid only at its own
depth. While older years are loading, the signals keep using the newest months
that the calibration describes (`usable_months`), so deeper history changes
nothing until the calibration is run again. One made on a year or more stays
valid as history grows. The shipped file holds both: 3-4 months (17 December)
and 12-17 months (18 December).

The nightly cycle calibrates again every 28 days (services/analytics/recalibrate.py):
up to 2,500 tenders and 2,500 direct awards from the last six months, each with a
year or more of history before it. The new full-history entry replaces the old
one of its procedures group; shallow entries stay. By hand, for another period:

```bash
for kind in COMPETITIVE DIRECT; do
  python scripts/backtest_bid_signals.py --since 2026-07-01 --until 2026-12-15 \
    --limit 3000 --procedures $kind --calibrate
done
```

`--calibrate` stores the result in `analytics_calibrations`; running processes
use it within ten minutes. No image rebuild is needed.

Tenders awarded July to mid-December 2026, 3,000 of them, with 12-17 months of
history (the "check" half never set the bands):

| Score | Newcomers won, fit half | Check half |
|---|---|---|
| under 20 | 1.6% of 507 | 3.0% of 505 |
| 20-30 | 7.0% of 215 | 8.5% of 200 |
| 30-35 | 16.7% of 96 | 16.4% of 73 |
| 35-40 | 24.2% of 99 | 20.7% of 116 |
| 40-50 | 26.9% of 208 | 28.1% of 224 |
| 50-60 | 37.4% of 203 | 32.4% of 204 |
| 60 and up | 48.3% of 174 | 48.9% of 176 |

Direct awards of the same period, 3,000 of them:

| Score | Newcomers won, fit half | Check half |
|---|---|---|
| under 20 | 3.3% of 364 | 2.6% of 345 |
| 20-30 | 8.8% of 125 | 9.9% of 151 |
| 30-35 | 21.8% of 101 | 20.4% of 113 |
| 35-40 | 23.2% of 112 | 17.9% of 117 |
| 40-50 | 29.8% of 292 | 28.4% of 292 |
| 50-60 | 34.7% of 277 | 36.6% of 268 |
| 60 and up | 50.4% of 234 | 52.2% of 209 |

With the first-purchase bands (22 December; 2,500 per kind, same period, both
halves), for a company whose profile fits and that is new to the buyer:

| Verdict | Tenders: newcomers won | Direct awards: newcomers won |
|---|---|---|
| Go | 42.8% of 754 | 35.1% of 1,518 |
| Consider (weak odds) | 19.3% of 539 | 12.7% of 385 |
| Skip | 2.9% of 1,207 | 2.5% of 597 |

Before the split (20 December, same sample), Go was 34.5% of 1,123 tenders and
Skip 4.0% of 1,239. Buyers that bought this kind of work before give newcomers
less than the mixed bands said, so about 370 tenders moved from Go to Consider;
the 32 Skips that were first purchases (newcomers won 15) are gone.

Earlier check on 2,000 other past awards per kind (seed `check-2`), judged for a
company whose profile fits and that is new to the buyer:

| Verdict | Tenders: newcomers won | Direct awards: newcomers won |
|---|---|---|
| Go | 34.6% of 942 | 32.3% of 1,364 |
| Consider (weak odds) | 14.5% of 124 | 10.7% of 196 |
| Skip | 4.2% of 934 | 2.5% of 439 |

Where the reason was the same winner, that company won again 76% (tenders)
and 72% (direct awards) of the time.

With a full year loaded, newcomers won 19% of these tenders; with four months
the same measure said about 40%, because suppliers of a year ago looked new.

## What it does not say

- The odds describe newcomers as a group. They are not the reader's own chance
  and do not know how good the reader's offer is.
- With under 12 months of history, "new" means no award in those months. The
  sentence under "Can I win?" says so, and a Go is marked low certainty. A Skip
  is safer: newcomers hardly win even under this loose definition.
- A buyer whose winners are all known suppliers may simply have had no new
  bidders. The verdict states what happened, never why.
- If the reader already supplies this buyer, the odds do not apply to them.
  The app can tell only when the profile holds the company's ΑΦΜ.
- The requirements are only as good as what was read. A notice that is only a
  summary, or a PDF over 200 pages, gives few or no terms, and the model can
  miss a term. The quote and page of each term let the owner check.

## Stored verdicts

`tender_verdicts` holds the verdict of up to 300 best-scored open tenders per
workspace. It is rewritten after each scoring run. The tender page always
computes its own, so the list can lag until the next run.

## Speed of the list

`/v1/intelligence/opportunities` took 16 s on 800,000 acts. It now narrows to
the workspace first, states the quality gate as a join
(`services/analytics/quality_gate.py`, the same rule as
`procintel_act_is_analytics_eligible`, compared act by act in a test), and looks
up finished tenders per process. The worst case tested takes under 2 s.
