# ProcIntel bid intelligence: backlog

Date: 1 December 2026
Status: proposed backlog. Nothing below is implemented unless marked as existing.
Replaces: the 1 December "network intelligence" draft in this file. That draft
framed ProcIntel as an investigation tool. The product owner has since set the
goal: **help an SME owner decide whether a tender is worth bidding on, and how
to win it.** ProcIntel is not a political tool.

## 1. Vision

For every tender an SME sees, ProcIntel answers six questions in one page, with
evidence behind every number:

1. **Can I bid?** Do I meet the requirements, or do I need a partner?
2. **Can I win?** Who usually wins here, how often do newcomers win, how many
   companies bid?
3. **At what price?** How far below budget do winning bids land?
4. **Is this buyer worth it?** Does it spread its work, change contracts after
   award, and pay on time?
5. **Who will I face?** Who the likely competitors are, how strong they are
   locally, and what they charge.
6. **What is coming next?** Which tenders will appear in my markets soon.
7. **What changed, and why now?** How a buyer's or market's pattern shifted
   around an event (a new administration, a rule change, an emergency, a funding
   call), on request for any event.

The answer arrives as a **Bid Decision Brief** with a clear verdict (section 4).
Everything else in this backlog exists to make that brief accurate, complete
and trustworthy.

Where this beats competitors such as Govadi: they score how well a tender fits
the company. ProcIntel adds whether the company can win, at what price, against
whom, and whether the buyer pays, using the full award, contract and payment
history.

## 2. Principles

- **Evidence for every claim.** Each figure links to the source records behind
  it. Every signal shows its sample size, period and comparison group.
- **Base rates, not black boxes.** Prefer "newcomers won 2 of 18 comparable
  tenders in 3 years" over an unexplained score. A probability is shown only
  after outcome data has calibrated it (section 7.10).
- **Missing is not zero.** A signal without enough data says so
  (`INSUFFICIENT_DATA`, `SOURCE_UNAVAILABLE`) and the brief shows the gap.
- **No hindsight.** A signal for a tender uses only data published before that
  tender. This also makes backtesting honest.
- **Count once.** A contract published in two systems is one contract. A revised
  total replaces the earlier total; an amendment is applied once; a consortium's
  value is never credited in full to every member.
- **Facts and patterns, never political attribution.** ProcIntel analyses
  companies, buyers, officials in their public role, and events, because that is
  how an SME learns that one company gets all the money and a bid would be
  wasted. It never labels an assessment, a buyer or a person with a political
  leaning or motive (left or right), and never computes corruption or
  favouritism probabilities. Personal data follows the product spec's section
  41.2: minimisation, retention limits and a correction process, with a
  data-protection impact assessment (DPIA) before person-level features go live.
- **Structured data first, LLM second.** Where a source gives a field as data
  (supplier ΑΦΜ, CPV, amount, number of bids), parse it deterministically. Use an
  LLM only for unstructured text, with citations and validation (section 8).
- **Polite collection.** Respect robots.txt, terms and rate limits; identify the
  crawler; keep provenance and content hashes.

## 3. Where we stand (measured 1 December 2026)

### Local data readiness

Measured on the local development database.

| Needed for | Measure | Today | Target |
|---|---|---|---|
| Freshness | Latest crawled record | 4 August 2026 | Under 48 hours old |
| Schema | Migrations applied | 44 of 63 | All |
| Who wins | Contracts naming a supplier | 1,563 of 49,764 (3%) | ≥95% |
| Who wins | Awards naming a supplier | 1,454 of 38,296 (4%) | ≥95% |
| Prices | Contracts with an amount | 7,108 of 49,764 (14%) | ≥95% |
| Markets | Processes with a primary CPV | 1 of 49,213 | ≥95% |
| Price to win | Processes with budget and award value | 914 | ≥80% of awarded processes |
| Deadlines | Notices with publication and deadline dates | 25,566 of 39,717 (64%) | ≥95% |
| Payment speed | Processes with a contract and a payment | 15,539 | All that have both |
| Contract timing | Contracts with a start date | 0 | Where published |
| Company profiles | Companies with ΓΕΜΗ data | 3 of 8,900 | All Greek suppliers |
| Bidders | Losing bidders known by name | 11 | Where published |

**The source has what we need.** Fresh ΚΗΜΔΗΣ award and contract records carry
the supplier name and ΑΦΜ (`contractingDataDetails.contractingMembersDataList`),
CPV codes (`objectDetailsList[].cpvs`), budget and amounts, and contracts carry
the number of bids (`maxBidsSubmitted`). In a 1 December sample all 35 awards
and 35 contracts had all of these. The local gaps come from lifecycle
placeholder acts that were never fetched, and from records processed in August
by older code. Payment records do not name the supplier; they reach it through
their contract.

### Source status

| Source | Status | What it gives the brief |
|---|---|---|
| ΚΗΜΔΗΣ | Works | Requests, notices, awards, contracts, payments, winners, bids count, CPV, NUTS |
| ΚΗΜΔΗΣ documents | Works | Tender and contract PDFs; text extracted, OCR for scans |
| Διαύγεια | Works after the 1 December link fix; existing records need re-processing | Award decisions (bidder lists and prices in text), commitment and payment decisions |
| TED | Works (manual backfill fixed 1 December) | EU tenders and awards; tenders received per lot (field BT-759, not yet requested) |
| ΓΕΜΗ | API key received 1 December and verified | Legal form, status, address, municipality, ΚΑΔ, capital, incorporation date, website, email, dated management roles. No shareholders for ΑΕ companies |
| ΑΝΑΠΤΥΞΗ 2007–13, 2014–20 | Works; contractor search takes about 31 s, over the 30 s timeout | Funded projects, beneficiaries, contractors, budgets, payments |
| ΑΝΑΠΤΥΞΗ 2021–27 | Portal offers only four aggregate charts | Needed for the upcoming-tender pipeline; alternative sources in DATA-07 |
| ΜΕΦ | Unavailable on 1 December (HTTP 500, timeouts) | Payment confirmation |
| VIES | Works | EU VAT validity for foreign competitors |
| data.gov.gr, INSPIRE | Work; Κτηματολόγιο map service URL returns 404 | Municipal units, schools, NUTS and postal regions |

### Progress on 1 December 2026

Work runs on a candidate copy of the database (`procintel_candidate_20261201`);
the running app still uses `procintel` until the switch-over in DATA-01.

| Item | Status |
|---|---|
| DATA-01 | Backup taken and restore-verified (`~/procintel-backups/procintel-20261201T145741Z.dump`); candidate migrated to 63; images rebuilt; catch-up crawl running (four workers, about 150 records a minute); switch-over pending |
| DATA-03 | `scripts/reprocess_khmdhs_raw.py` added. Awards and contracts with a stored record: suppliers restored on 6,527 acts, 0 failures. Full pass over all records (CPV, Διαύγεια links, bid counts) running |
| DATA-04 | `process_rollups` view added and refreshed with the other marts; primary CPV synced to processes (1 → 15,225); awarded processes with a known winner: 7,772 of 7,777 |
| DATA-05 | ΓΕΜΗ enrichment running at 8 requests a minute for about 8,300 suppliers |
| DATA-07 | ΑΝΑΠΤΥΞΗ timeout raised to 90 s (`ANAPTYXI_REQUEST_TIMEOUT_SECONDS`) |
| W-01–W-04, B-01, B-03, P-01, T-01 | First version in `services/analytics/bid_signals.py`, as-of the tender date, with comparison-group widening and minimum samples; in the bid report as `winnability` and `bid_signals`; a locked market turns BID into CONDITIONAL |
| Backtest | `scripts/backtest_bid_signals.py`. First run showed short history makes every winner look like a newcomer, so verdicts now require 12 covered months of awards before the tender, else UNKNOWN |
| Bid report UI | "Μπορώ να κερδίσω;" section: verdict, comparison group, history depth and every signal, muted when data is insufficient; likely competitors as a ranked list |
| W-06, B-02, B-05, B-06, B-07 | Implemented: likely competitors, procedure mix and repeat direct awards, cancellation rate (only where ΚΗΜΔΗΣ states the flag; needs re-processed records), the buyer's usual deadline, newcomer-friendliness (history-gated) |
| Data | Frozen on request; award history covers about three months, so verdicts stay UNKNOWN until history is loaded |
| Money, not counts | Concentration (W-02, B-01) is measured in € first: each award naming one winner is credited to it; consortium and multi-member value is shown as unallocated. Counts stay alongside. Limit: multi-lot awards without per-member amounts stay unallocated until lot-level values are used |
| R-01–R-03 (first version) | Regional strength per likely competitor: base from the NUTS declared in awards (migration 64, filled on re-processing) or the ΓΕΜΗ postcode (NUTS reference tables loaded into the candidate), share of its contracts in the tender's region, tenure with the buyer; Strong / Moderate / Weak / None with reasons; ΓΕΜΗ website shown |
| W-05 per-CPV market view | `GET /v1/markets/cpv/{prefix}?nuts=` and the `/markets/[cpv]` page (linked from the sidebar and from the bid report's comparison group): market size, winners by money with base region and website, value HHI, "same supplier again" rate and who followed whom at the same buyer for the same 8-digit CPV, buyers and their main supplier, regions, price to win, bids, deadlines, non-competitive share. Same rules as the bid signals |
| Web intelligence (16 December) | Competitor websites, publisher media and ΓΕΜΗ filings, described in [web-intelligence.md](../architecture/web-intelligence.md): WEB-01 (ΓΕΜΗ website or e-mail domain; no search), WEB-02/03 (polite crawl, facts with source page and quote; no page snapshots), MED-01/02 (9 publishers, feeds and site search, rule-based categories), C-03 and R-04/R-05 in the W-06 regional rating. Company page section, rival badges in the bid report, daily step with budgets. Filing kinds and fiscal years corrected on 16 December (`reclassify-filings`) |
| W-07, W-08, AI-01 (16 December) | "Who beats whom" on the company and CPV market pages, from bidder lists in award decisions, with page and quote: [head-to-head.md](../architecture/head-to-head.md). Rules only; offer prices and rankings not included |
| Verdict (17 December) | Go / Go with partner / Consider / Skip with one sentence and five answers, on the tender page, the report and the list: [verdict.md](../architecture/verdict.md). Replaces the score-based BID/NO-BID. Newcomer odds calibrated on past tenders and checked on a held-out half; like is compared with like (tenders with tenders). Supersedes the 12-month rule above |
| Not started | FND-04 signal registry; C competitor page (beyond the web and head-to-head sections), D, V, K, F; retention and correction workflow for web data (before release) |

### Existing components to build on

- **Bid report** ([bid_report.py](../../services/product/bid_report.py)):
  BID/NO-BID recommendation with reasons and a PDF. Becomes the Bid Decision Brief.
- **Opportunity scoring**
  ([opportunity_scoring.py](../../services/analytics/opportunity_scoring.py)):
  explainable CPV, buyer, value and timing scores. Its competition score is a
  placeholder (75 if no known supplier, 45 otherwise); W-signals replace it.
- **Competitor participation** ([services/competitors](../../services/competitors/README.md)):
  evidence-backed winners and bidders, head-to-head counts.
- **Analytics marts** ([analytics_marts.sql](../../db/marts/analytics_marts.sql)):
  market value, supplier market share, market HHI, buyer concentration,
  supplier dependency, incumbent signals, contract modifications, cycle times,
  payment execution and renewals, by CPV prefix, NUTS region and year.
  Several stage-1 signals start from these. `process_rollups` (added
  1 December) is the per-process layer that the bid signals use.
- **Unit-price comparison**
  ([unit_prices.py](../../services/analytics/unit_prices.py)): exact-match
  comparisons with at least three other processes.
- **Renewals, framework expiry, risk indicators** in the intelligence API.
- **Requirement extraction** from tender documents
  (`extract_requirement_candidates` in the document-intelligence router).
- **LLM client** ([llm.py](../../services/intelligence/llm.py)): optional,
  provider-configurable, and callers must provide a non-AI fallback.
- **Entity resolution** with ΑΦΜ normalisation, merge review and undo.
- **Decision-maker records** ([decision_makers.py](../../services/intelligence/decision_makers.py)):
  officially sourced buyer stakeholders. Διαύγεια decisions also come with
  signer records (fetched into the raw store), so who signed an award is
  structured data, not a name guess.
- **Business profiles** with CPV scope: the SME's own profile, to be extended
  with qualifications (section 7.4).

## 4. The Bid Decision Brief

One page per tender, on screen and as PDF, generated from the signals below.
Illustrative example (invented figures):

```text
ΠΡΟΜΗΘΕΙΑ ΕΞΟΠΛΙΣΜΟΥ ΠΛΗΡΟΦΟΡΙΚΗΣ — Δήμος Χ · budget €180,000 · deadline in 16 days

VERDICT: GO WITH PARTNER
  ✔ Within your CPVs and region
  ✖ Requires 3 similar projects in 5 years; you have 1 → partner suggestions below
  ✔ Market is open: 9 different winners in 24 comparable tenders; newcomers won 5 (21%)
  ⚠ Incumbent ACME ΑΕ won this buyer's last 3 IT tenders; head office in same regional unit
  ✔ Buyer pays in a median of 74 days (cohort median 96)

PRICE TO WIN   winning bids were 9–17% below budget (median 12%, 24 tenders, 2023–2026)
COMPETITION    median 4 bids per tender (range 1–9); likely bidders: ACME ΑΕ, Beta ΙΚΕ, Gamma ΟΕ
BUYER          top supplier share 31% · 6% of contracts amended upward (median +8%) · 2 cancellations in 3 years
TENDER DESIGN  16-day window vs cohort median 22 days · no brand-specific requirements found
EFFORT         4 documents, 63 pages · ISO 9001 and guarantee letter required
COVERAGE       awards 98% · payments 71% · bidder lists 40% of cohort · data as of 30 Nov 2026
```

Verdicts: **Go**, **Go with partner**, **Consider**, **Skip**. The verdict is a
transparent rule set over the signals (eligibility, winnability, economics,
risk), with thresholds in configuration. Every verdict lists the reasons that
produced it. Thresholds are tuned by backtesting (section 10) and later by the
SME's own outcomes (section 7.10).

## 5. Stage 0: data that makes it work (P0)

The brief is only as good as these items. They come first.

### DATA-01 Running again and fresh

- [ ] Back up the database, apply migrations 45–63, restart the API and
  scheduler, and let the enrichment queues drain.
- [ ] Catch up from 5 August. The scheduler processes one 30-day window per day,
  so allow a one-off catch-up command that runs the windows back to back.
- [ ] Freshness monitor: alert when any source's last success is older than
  48 hours. Show freshness in the brief.

**Acceptance:** every source shows a successful fetch within 48 hours; the
catch-up completes without gaps between window boundaries.

### DATA-02 Fill placeholder acts

- [ ] Fetch the full ΚΗΜΔΗΣ record for every lifecycle reference (ΑΔΑΜ) that has
  no payload, using the `referenceNumber` filter. Budget it per day and resume
  safely.
- [ ] Mark acts whose record cannot be fetched, instead of leaving silent stubs.

**Acceptance:** ≥95% of award and contract acts have a supplier, amount and CPV;
the remainder carry a reason.

### DATA-03 Re-process stored raw records

- [x] Re-run the current normaliser over the raw store (suppliers from
  `contractingMembersDataList`, CPVs from `objectDetailsList`,
  `maxBidsSubmitted`, `contractBudget`, all ΑΔΑ fields) without re-fetching.
- [x] Resumable (`--start-after`), reports counts per batch. Each run appends
  provenance rows, so re-process an act once rather than repeatedly.
- [ ] Re-link Διαύγεια decisions for existing records (1 December fix).

**Acceptance:** coverage figures in section 3 meet their targets for records
already in the raw store; a second run changes nothing.

### DATA-04 Process-level rollups

- [x] Compute per process: primary CPV and CPV set, NUTS, estimated value,
  awarded value, current contract value, winner(s), number of bids, procedure
  type, publication date, deadline, award date, contract dates, first and last
  payment.
- [ ] Recompute incrementally when an act changes.

**Acceptance:** a process with notice, award, contract, amendment and payments
shows one consistent row; values reconcile to the underlying acts.

### DATA-05 ΓΕΜΗ company enrichment

- [ ] Enrich every Greek supplier and buyer ΑΦΜ (API key now configured; 8
  requests per minute, about 4,000 per day).
- [ ] Store legal form, status, incorporation date, capital, ΚΑΔ, head office
  address and municipality, branches, website, email, and dated management roles
  as registry facts.
- [ ] Refresh active competitors monthly.

**Acceptance:** ≥95% of suppliers active in the last three years have a current
company record.

### DATA-06 TED completeness

- [ ] Request tenders received per lot (BT-759), lot identifiers and award values.
- [ ] Link TED notices to ΚΗΜΔΗΣ processes where they describe the same tender.

### DATA-07 ΑΝΑΠΤΥΞΗ

- [x] Raise the request timeout to about 90 s for contractor searches (31 s observed).
- [ ] Run 2007–13 and 2014–20 enrichment for all suppliers and buyers.
- [ ] 2021–27: validate, in this order, the programmes' published lists of
  operations (EU Regulation 2021/1060, Art. 49), the EU Kohesio portal, and a
  request to the ΕΣΠΑ General Secretariat for project-level API access. Pick
  the source with project, beneficiary, budget and dates.

**Acceptance:** 2021–27 approved projects are queryable by beneficiary and
region, with their source and date.

### DATA-08 Other sources

- [ ] ΜΕΦ: keep retrying through the queue; mark payment confirmation unavailable
  while it is down.
- [ ] Κτηματολόγιο: find the current map service URL (low priority).
- [ ] Source coverage catalogue: per source and field, what is available, partial
  or unavailable, shown in the brief's coverage line.

## 6. Shared foundations (P0)

- **FND-01 Comparison groups.** A reusable definition of "comparable tenders":
  CPV at a chosen depth, NUTS region, buyer type, value band, procedure type and
  period, with automatic widening when the sample is too small. Every signal
  states which group it used.
- **FND-02 As-of computation.** Every signal can be computed as of a date, using
  only data published before it.
- **FND-03 Counting and money rules.** Separate units (process, lot, award,
  contract, amendment, payment) and value types (budget, award, current contract
  value, amendment delta, payment). Net vs gross and currency kept explicit.
- **FND-04 Signal registry.** Each signal has an ID, version, formula,
  population, minimum sample, parameters and status values. Results return
  numerator, denominator, sample, coverage and evidence links.
- **FND-05 Identity.** Reuse ΑΦΜ-based entity resolution for companies and
  buyers; buyer hierarchies (municipality and its legal entities) as an explicit,
  dated grouping.

**Acceptance:** a saved brief can be regenerated from its as-of date and
parameters with the same numbers; its counts reconcile with an exported record list.

## 7. Signal modules

Each module feeds the brief and has its own page. Status is relative to the
data available after stage 0.

### 7.1 Winnability and competition (W): who beats whom — P1

| ID | Signal | Definition |
|---|---|---|
| W-01 | Incumbent | Supplier(s) that won the buyer's previous comparable tenders, with tenure and streak length |
| W-02 | Market openness | Distinct winners, top-winner share and HHI in the comparison group |
| W-03 | Newcomer win rate | Share of comparable tenders won by a supplier with no prior contract with that buyer |
| W-04 | Competition intensity | Distribution of bids per tender (`maxBidsSubmitted`, TED BT-759) |
| W-05 | Market map | Per CPV × region: volume, growth, openness and newcomer rate, so the SME sees where it can win |
| W-06 | Likely bidders | Companies that won or bid in the comparison group recently, ranked by frequency |
| W-07 | Head-to-head | For two companies: shared tenders, who won and at what price. Needs bidder lists (AI-01) |
| W-08 | Win/loss record per company | Wins, and losses where bidder lists exist, by CPV, buyer and region |

**Acceptance:** for a synthetic buyer with five comparable tenders (four won by
A, one by newcomer B), W-01 reports A with a 4-tender streak broken once and
W-03 reports 1 of 5. A group below the minimum sample widens or reports
`INSUFFICIENT_DATA`. Head-to-head never treats a CPV overlap as competition.

### 7.2 Buyer profile (B) — P1

| ID | Signal | Definition |
|---|---|---|
| B-01 | Supplier concentration | Top supplier share, top-3 share and HHI of the buyer's awards, in a stated scope; unattributed value shown separately |
| B-02 | Procedure mix | Shares of open procedures, direct awards and negotiated procedures; repeat direct awards to the same supplier |
| B-03 | Payment speed | Days from contract to first payment and to final payment, versus the cohort |
| B-04 | Contract changes | Share of contracts amended, median value uplift and time extension |
| B-05 | Cancellations | Share of tenders cancelled or re-tendered |
| B-06 | Deadline habits | Median submission window by procedure type |
| B-07 | Newcomer-friendliness | The buyer's W-03 across all its CPVs |
| B-08 | Purchasing calendar | When the buyer usually tenders each category; contracts ending soon |

**Acceptance:** a buyer with €100,000 awarded (€40,000 to A, €30,000 to B,
€30,000 unattributed) shows A at 40% with 30% unattributed, not 57%. Payment
speed excludes contracts without any payment and says how many were excluded.

### 7.3 Price intelligence (P) — P1

- [ ] **P-01 Award discount:** distribution of (budget − award value) ÷ budget
  in the comparison group, net values only.
- [ ] **P-02 Price to win:** a band (for example the 25th–75th percentile of
  winning discounts) with sample size and period.
- [ ] **P-03 Unit prices:** extend the existing exact-match comparison with
  reviewed item equivalence and quantity bands.
- [ ] **P-04 Abnormally low bids:** the share of winning bids far below the
  group, as a warning that low pricing may follow.
- [ ] **P-05 Competitor price habits:** a competitor's typical discount in the group.

**Acceptance:** gross and net values are never mixed; revisions of the same
award do not count twice; a group with fewer than the minimum sample shows no band.

### 7.4 Tender design and fit (T) — P1/P2

- [ ] **T-01 Deadline window:** days from publication to deadline versus the
  group median for the same procedure type (P1).
- [ ] **T-02 Requirement extraction:** turnover, similar-project experience,
  certifications, staff, guarantees and location requirements, with page
  citations (extend the existing extractor; AI-02 for hard cases) (P2).
- [ ] **T-03 SME qualification profile:** extend business profiles with
  turnover, completed projects, certifications, staff and regions (P1).
- [ ] **T-04 Eligibility check:** requirements versus the SME profile: meets,
  gap, or unknown, each with the requirement quoted (P2).
- [ ] **T-05 Tailoring signals:** brand or model names, unusually narrow
  requirements versus similar tenders, short windows. Shown as "check this",
  never as an accusation (P2).
- [ ] **T-06 Effort estimate:** documents, pages and required certificates and
  guarantees (P2).

### 7.5 Contract economics (E) — P1

- [ ] **E-01 Lifecycle timeline** per process: award, contract, amendments, payments.
- [ ] **E-02 Uplift:** initial versus current value; an amendment delta and a
  restated total are not both added.
- [ ] **E-03 Cash-flow exposure:** expected payment delay (B-03) applied to the
  contract value, so the SME sees how long its money is tied up.

**Acceptance:** an initial €100,000 contract with a €10,000 amendment, later
restated at €115,000, shows a current value of €115,000 and uplift of 15%, not €225,000.

### 7.6 Competitor profiles (C) — P2

- [ ] **C-01 Company card** from ΓΕΜΗ: legal form, age, capital, status,
  head office, branches, ΚΑΔ, website, and dated management roles (board,
  managers, legal representatives) as published in the registry.
- [ ] **C-06 Shared management:** other companies where the same registry
  person holds a role. ΓΕΜΗ gives names without a person identifier, so matches
  are candidates until confirmed by a second fact (same ΑΦΜ in a document,
  same address, or reviewer confirmation).
- [ ] **C-02 Public contract history:** wins by year, buyer, CPV and region,
  values and typical discount.
- [x] **C-03 Website profile** (WEB-02): services, certifications, stated public
  clients and locations, each linked to the page it came from. *(16 Dec: company
  page section "Παρουσία στο διαδίκτυο".)*
- [ ] **C-04 Workload:** contracts running at the same time (value and count),
  as context, never as a finding.
- [ ] **C-05 Partners:** consortium members and subcontractors where published.

### 7.7 Regional strength (R) — P2

A rating per competitor and region: **Strong / Moderate / Weak / None**, with reasons.

- [ ] **R-01 Location:** head office or branch in the buyer's municipality,
  regional unit or region (ΓΕΜΗ; website addresses as support).
- [ ] **R-02 Regional share:** share of the company's public contract value in that region.
- [ ] **R-03 Tenure:** years and number of contracts with this buyer and with
  other buyers in the region.
- [ ] **R-04 Local references:** regional public clients named on its website (WEB-02).
  *(Partly done 16 Dec: offices listed on a verified site count in the regional rating;
  named public clients are stored and shown but do not yet count.)*
- [ ] **R-05 Local media presence** (MED-01): news about the company's work in
  the region, and the people the press links to it, each with the article.
  *(Partly done 16 Dec: mentions by a regional publisher of the tender's region count;
  people in the press are not linked.)*
- [ ] **R-06 Local ties of management:** management roles (C-01, C-06) in other
  companies or organisations of the same region.

**Acceptance:** a company registered in Athens that delivers projects in Crete
shows both facts and is not relabelled as Cretan; the rating's reasons list each
contributing fact with its source.

### 7.8 Pipeline and early warning (F) — P2

- [ ] **F-01 Procurement requests:** ΚΗΜΔΗΣ requests in the SME's CPVs and
  regions, weeks before the notice.
- [ ] **F-02 Renewals:** contracts ending in the next 3–12 months (extend the
  existing renewals endpoint with W and B signals).
- [ ] **F-03 Framework expiry:** existing alerts, linked to W-signals.
- [ ] **F-04 Funded projects not yet tendered:** ΑΝΑΠΤΥΞΗ projects (2021–27 via
  DATA-07) whose beneficiary has not yet published matching tenders.
- [ ] **F-05 EU prior information notices** from TED.
- [ ] **F-06 Alerts:** "new tender in a market you can win", combining fit,
  openness and newcomer rate; reuse existing alert delivery.

### 7.9 Partner finder (K) — P2

- [ ] **K-01 Gap-driven search:** for each eligibility gap (T-04), find companies
  that won comparable work in the region and could fill it.
- [ ] **K-02 Complementary, not competing:** prefer companies whose CPVs
  complement the SME's and who rarely compete with it (W-07).
- [ ] **K-03 Track record together:** existing consortia and subcontracting
  links where published.

**Acceptance:** suggested partners show why they were suggested (gap covered,
comparable wins, region) and never include the tender's likely incumbent.

### 7.10 Decision makers (D) — P2

Officials in their public role, from published decisions.

- [ ] **D-01 Signers:** who signs each buyer's award, contract and payment
  decisions, from Διαύγεια signer records (structured IDs, not name matching).
- [ ] **D-02 Committees:** evaluation and acceptance committee members named in
  decisions (AI-01), with the decision cited.
- [ ] **D-03 Signer patterns:** award concentration per signer or committee,
  normalised by the volume they handled, for example "80% of the IT awards
  signed by this unit went to one supplier".
- [ ] **D-04 Role changes:** when signers or committee members change, linked
  to the events module (V).

**Acceptance:** an official listed in a directory is not treated as having
signed a decision; same-name officials in different bodies stay separate unless
Διαύγεια gives the same signer ID.

### 7.11 Events (V) — P2

Analysis of any event, on request, and of a maintained event register.

- [ ] **V-01 Event register:** administration changes after local and national
  elections, appointments, procurement-rule and threshold changes, emergencies
  (floods, fires), funding calls; each with date, scope (buyer, region,
  national) and source. Users can add an event with a source.
- [ ] **V-02 Before/after analysis:** for a buyer, region or market: supplier
  shares, newcomer rate, direct-award share, prices, deadlines and number of
  bids, in explicit windows around the event.
- [ ] **V-03 Comparison controls:** the same windows for similar buyers or
  regions not affected by the event, seasonality, and source-coverage changes,
  so a change in data coverage is not mistaken for a change in behaviour.
- [ ] **V-04 Change detection:** flag lasting changes (for example a new
  dominant supplier after an administration change) and link them to nearby
  events in the register, described as timing, not cause.

**Acceptance:** a jump that coincides with an ingestion expansion is reported as
a coverage change; every comparison shows its windows, groups and sample sizes;
no output attributes a political motive.

### 7.12 Outcome learning (O) — P3

- [ ] **O-01 Decision log:** the SME records bid or no-bid, its price, and the outcome.
- [ ] **O-02 Automatic outcomes:** detect the award for tenders the SME bid on.
- [ ] **O-03 Calibration:** tune verdict thresholds and, once enough outcomes
  exist, show a calibrated win likelihood alongside the base rates.
- [ ] **O-04 Win/loss review:** what the winner did differently (price, tenure, location).

## 8. External enrichment and LLM-assisted extraction

### Company websites (WEB) — P2

- [ ] **WEB-01 Discovery:** take the website from ΓΕΜΗ; else the email domain;
  else a search, accepted only when the page shows the company's ΑΦΜ or exact
  registered name. *(Partly done 16 Dec: ΓΕΜΗ website, e-mail domain and manual entry; no
  search yet.)*
- [x] **WEB-02 Profile crawl:** a few pages per site (home, about, services,
  references, certifications, contact). Respect robots.txt; identify the crawler;
  rate-limit per domain; store snapshots with hashes; refresh quarterly.
  *(16 Dec: done, with per-IP pacing too; no page snapshots are stored (facts
  keep page and quote) and sites refresh every 30 days.)*
- [ ] **WEB-03 Extraction:** services, certifications, named public clients,
  addresses. Structured parsing first, AI-03 for free text. Each fact links to its page.
  *(Partly done 16 Dec: structured parsing done; AI-03 not used.)*

### Media (MED) — P3

- [x] **MED-01 Company mentions:** regional and national news mentioning a
  competitor together with a buyer, project, region or person. Sources: news
  sites' RSS feeds and search, within their terms. *(16 Dec: company mentions
  from 9 publishers' feeds and site search; 6 feeds readable on 15 Dec.)*
- [ ] **MED-02 Classification:** "project announcement", "award", "dispute",
  "other", with the article linked (AI-04). *(Partly done 16 Dec: rule-based categories
  AWARD, PROJECT, DISPUTE, CORPORATE, OTHER; AI-04 not used.)*
- [ ] Rules: every mention links to its article; a person named in the press
  is linked to a company only as a sourced mention, and to a registry person
  only after confirmation (as C-06); media alone is never a verdict reason.

### LLM-assisted extraction (AI) — P2

Reuse [llm.py](../../services/intelligence/llm.py). Rules for every use:
structured output schema; a citation (document, page, quoted text) for every
extracted value; deterministic checks (ΑΦΜ checksum, amounts consistent with
structured data, dates in range); confidence and a review queue for doubtful
results; caching by document hash; a daily cost budget per tenant; never used
for fields the source already gives as data; precision and recall measured on a
labelled set before a use is switched on.

| ID | Use | Input | Output |
|---|---|---|---|
| AI-01 | Bidder lists | Διαύγεια award decisions, evaluation minutes | Bidders, ΑΦΜ, offered prices, rankings, exclusions; unlocks W-07, W-08 |
| AI-02 | Tender requirements | Tender documents | Requirements with thresholds (T-02) |
| AI-03 | Website facts | Crawled pages | Services, certifications, clients, locations |
| AI-04 | Media classification | Articles | Mention type and the entities named |
| AI-05 | Brief summary | The computed signals | A short plain-language summary that only restates computed facts and cites them |

**Acceptance:** an extracted bidder whose ΑΦΜ fails the checksum goes to review;
a summary sentence without a citation is rejected; disabling the LLM leaves every
signal computable except the AI-dependent ones, which show as unavailable.

## 9. Boundaries

In scope: companies, buyers, officials in their public role, events, and the
patterns among them, stated as facts with evidence.

Out of scope:

- Attributing a political leaning or motive (left or right) to any assessment,
  buyer, official or company.
- Corruption, favouritism or collusion probabilities. Concentration, tailoring
  and signer patterns are stated as facts and "worth checking", with evidence.
- Inferred family ties or private relationships. A shared surname or a
  name-only match is never a link.

Personal data (management roles, signers, committee members, people named in
the press) follows the product spec's section 41.2: minimisation, retention
limits, a correction process, and a DPIA before release.

## 10. Quality and evaluation

- **Backtesting:** compute signals as of each historical tender's publication
  date and compare with the actual outcome. Report, for example, how often the
  named incumbent won again and how well newcomer rates matched results.
  Verdict thresholds are tuned on this, not set by guesswork.
- **Reconciliation:** totals in briefs reconcile with exported record lists.
- **Extraction quality:** per AI use, precision and recall on a labelled sample
  before release, re-measured each quarter.
- **Performance:** a brief renders in under 3 seconds for a typical tender on
  the full dataset; market maps under 5 seconds.
- **Coverage honesty:** every brief shows its coverage line; a brief built on
  thin data says so in its verdict reasons.

## 11. Delivery stages

| Stage | Deliver | Gate |
|---|---|---|
| 0 Data foundation | DATA-01 to DATA-05, FND-01 to FND-05 | Data under 48 h old; ≥95% of awards and contracts with supplier, amount and CPV; process rollups reconcile |
| 1 Can I win? | W-01 to W-06, B-01 to B-08, P-01 to P-04, T-01, T-03, E-01 to E-03; Brief v2 with verdict; replace the scoring placeholder | Backtest report reviewed; brief shows reasons, base rates and coverage for any tender |
| 2 Know your rivals | C, R, D, V, WEB, T-02, T-04 to T-06, K, AI-01 to AI-03, W-07, W-08, DATA-06, DATA-07 | Competitor, regional, signer and event views complete with sources; AI uses pass their quality bar; DPIA done for person-level data |
| 3 See it coming | F-01 to F-06, MED, AI-04, AI-05, O-01 to O-04 | Pipeline alerts in production; outcome calibration running |

## 12. First tasks

1. DATA-01: back up, migrate, restart the scheduler, run the catch-up.
2. DATA-03, then DATA-02: re-process raw records, then fill placeholders; publish
   before-and-after coverage.
3. DATA-04 and FND-01 to FND-04: process rollups, comparison groups, as-of
   computation and the signal registry.
4. W-01 to W-04, B-01, B-03 and P-01: the first winnability, buyer and price
   signals, with a backtest.
5. Brief v2: verdict and reasons on top of the existing bid report.

All checkboxes start open. Existing components are reused only after their
behaviour is checked against the acceptance criteria above.
