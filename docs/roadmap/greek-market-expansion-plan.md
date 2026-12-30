# Expansion plan: what to take from Hermix, Greek market first

Written 25 December 2026. Updated 30 December 2026 with:
- a check of the Greek competitors' public pages;
- a second review the owner shared (ChatGPT Pro, 30 Dec);
- what was built on 28 Dec;
- the move to the ITML server.

Status: proposal. Items already built are marked as such.

## Why this plan

Hermix (hermix.com, run by Alstoria Global Tech, Bucharest) sells tender
monitoring, market intelligence and AI bid writing across Europe. On
25 December 2026 we compared it with ProcIntel. It is ahead on:

- partner finding;
- bid documents;
- AI inside the user's own assistant (MCP);
- team views;
- public pages and onboarding;
- running as a hosted service.

It names no Greek source, so in Greece it sees only what reaches TED. In 2025
ΚΗΜΔΗΣ recorded 175,416 contracts, and only 8,101 of them (4.6%) were above
€140,000. That is about the lowest amount that forces EU-wide publication.

ProcIntel's goal stays the same: one page per tender that tells an SME owner
to bid or skip, and answers the seven questions. Can I bid? Can I win? At what
price? Is this buyer worth it? Who will I face? What is coming next? What
changed, and why? An item from Hermix gets into this plan only if it does one
of two things:

- makes those answers better for a Greek SME, measured on the owner's
  20-tender test; or
- is needed before ProcIntel can be sold in Greece.

Matching Hermix feature for feature is not a reason.

### Greek competitors (public pages checked 30 December 2026)

The 25 Dec comparison missed these. What follows is only what their own pages
say. Their figures are self-reported, and no paid account was tested.

| Product | Sources it names | What it does | Advice | Price (excl. VAT) |
|---|---|---|---|---|
| **GOVADI** (govadi.gr) | ΚΗΜΔΗΣ (notices, requests, awards, contracts, payments); ΕΣΗΔΗΣ preliminary consultations; Διαύγεια; TED | CPV matching; AI fit report that reads the tender documents, scanned PDFs included; buyer and competitor profiles; 24-month market trends; digests; AI onboarding that proposes CPVs; MCP connector (Enterprise) | **BID / NO-BID / CONDITIONAL with a 0–100 score**, from the documents, the company profile, its track record, distance and competition. "Always advisory." No accuracy figures | Free (2 CPVs, 2 reports a month); €300 or €900 a year per company; Enterprise on request |
| **TenderPro** (tenderpro.gr, by Data Master) | ΚΗΜΔΗΣ only | Daily sync; one row per tender; requests listed before the notice and **linked to it when it is published**; direct-award list; competitor awards; active buyers; assignments, notes, CSV | None | €40 a month or €360 a year; 14-day trial |
| **Diavgis** (diavgis.gr) | Διαύγεια, ΚΗΜΔΗΣ, TED (3.09M acts) | Search, closing-soon list, top buyers by spend, entity pages; **API and MCP server** (listed in the Claude connectors directory); sample checklist of supporting documents, with gov.gr links | None | Free key; paid tiers not shown |
| **TenderSense** (tendersense.gr) | Not checked: the site refused the connection on 30 Dec (TLS error) | According to the review, bid management, dependent tasks, approvals and contract management | — | — |

**What this changes:**
- **An AI bid/no-bid answer is not unique in Greece.** GOVADI sells one from €300 a year.
- **Requests linked to later notices are not unique either.** TenderPro sells that for €360 a year.
- **Raw Greek data is free.** Diavgis offers it, with an AI connector.

ProcIntel's remaining differences:
- **Measured accuracy, published** on `/help#figures`. None of the three publishes any accuracy figure.
- **The buyer's payment record**, and the warnings for the current supplier and for repeat purchases.
- **The cost of a bid against what a win leaves**, per tender.
- **Readings with a page and a quote checked in code.**
- **The per-lot decision desk and the bid journal.**
- What Phases 1–2 add: company evidence, lot combinations, amendment impact, compliance checks and ΕΕΕΣ.

The price gap is large. ProcIntel's €99 or €349 a month is €1,188 or €4,188 a year, against GOVADI's €300 or €900 a year (4.4).

The review also names GovDash, Loopio and AutogenAI (international). Their
ideas are used below where they fit. Their pages were not checked.

## Rules for every item

- **Tests.** Every item gets integration tests next to its code
  (`tests/integration/test_<item>_db.py`) and unit tests for its pure logic.
  - Before an item is reported done, run unit, contract and integration tests.
  - The integration run uses a new, empty test database built by the recipe
    in HANDOFF: migrations, then marts, then `db/seeds/gemi_lexicons.sql`.
  - The Playwright e2e suite changes the live workspace, so it is not run.
    UI items are checked with axe (WCAG 2.2 AA), keyboard walks, `tsc` and
    `eslint`.
- **"Done" is measured.** Each item states a check on live data or on a
  fixture. A baseline is taken before the work starts.
- **Database.**
  - Schema changes go in `db/migrations/NN_*.sql`, and mart changes in
    `db/marts/`.
  - Applying them to the live database needs the owner's approval, as do
    DROP/CREATE of a mart and new indexes on large tables.
- **Personal data.**
  - Nothing comes from ΓΕΜΗ `persons`. No sole trader is named.
  - Buyers' staff names and e-mails are not shown.
  - The ΕΕΕΣ representatives are typed in by the user, stored per workspace,
    and can be deleted.
- **Competition law.** The partner finder uses only public award data.
  - ProcIntel never passes one workspace's bid plans, prices or interest in a
    tender to another workspace.
  - It does not carry messages between companies.
- **AI.**
  - Use the existing client (`services/intelligence/llm.py`, model
    `PROCINTEL_LLM_MODEL`, `store: false`).
  - Every claim about a document carries a page and a quote. The quote is
    checked in code, as in `requirement_reader.py`.
  - Generated text is labelled as a draft for the user to check before
    submitting.
- **Crawling.** Respect robots.txt, site terms and rate limits. Use the
  ProcIntelBot user agent. Do not work around a login or bot protection.
- **Web code.** Read the relevant guide in `apps/web/node_modules/next/dist/docs/`
  first (Next.js 16), as `apps/web/AGENTS.md` asks. Labels are in Greek.
- **Commits.** One commit per finished item, pushed when the owner asks.

## What already exists

So that no one rebuilds it:

| Area | Already there | Where |
|---|---|---|
| Can I bid? | AI reading of participation terms (kind, threshold, page, quote, status); read-ahead for Go/Consider | `services/intelligence/requirement_reader.py`, `docs/architecture/requirement-reading.md` |
| Company facts | ΓΕΜΗ record, recent public contracts, certificate register, filed turnover/profit | `tenant_certificates`, `company_financials`, `services/web_intel/financials.py` |
| Certificates of other firms | ISO numbers found on company websites | `services/web_intel/facts.py` (`CERTIFICATION`) |
| Bid workspace | tasks, requirements, comments, reminders, certificates | `apps/api/routers/bids.py`, `components/bid-workspace.tsx` |
| Proposal drafting | answer library, section drafting, Word export | `apps/api/routers/proposals.py`, `components/proposal-production.tsx` |
| Documents | ZIP of a tender's files, Word conversion, phrase monitors, full-text search | `apps/api/routers/document_tools.py`, `search_fulltext.py` |
| Pipeline | stages WATCHING → QUALIFYING → BID_NO_BID → BIDDING → WON/LOST/DROPPED, history | `opportunity_pipeline_items`, `opportunity_pipeline_history` |
| Tags and watches | generic tables, barely used (14 process tags, 1 buyer watch) | `tags`, `tag_links`, `workspace_watch_items` |
| Chat | 15 read-only tools (suppliers, competitors, company, compare, buyers, buyer, market, regions, changes, open tenders, tender report, price check, coming up, direct awards, measured accuracy) | `apps/api/assistant_tools.py` |
| API | REST with API keys and read/write scopes | `apps/api/auth.py` |
| Alerts | immediate, daily, weekly; e-mail, in-app, webhooks; HubSpot and Salesforce | `services/alerts`, `apps/api/routers/crm.py` |
| Selling | plans (Starter €99, Professional €349 a month, Enterprise on request), 14-day trial, Stripe checkout, onboarding suggestions | `apps/api/routers/commercial.py`, `onboarding.py` |
| Readiness in the verdict (28 Dec) | Go only after the mandatory terms are confirmed and the deadline, profile and gaps are checked; Check the invitation for direct awards; Watch for requests not yet announced | `services/product/verdict.py` |
| Decision desk per lot (28 Dec) | capabilities with dated evidence, published weights, price scenarios, competitor notes, preflight checks, DOCX/JSON review package | `apps/api/routers/decisions.py`, `docs/architecture/decision-desk.md` |
| Bid journal and own odds (28 Dec) | bids and outcomes; a personal forecast only after 60 resolved processes | `services/analytics/win_forecast.py` |
| Bid economics | cost of an offer, what a win leaves, Skip when a win would have to come more often than 1 in N | `services/product/bid_cost.py`, `docs/architecture/verdict.md` |
| Direct awards and repeats | requests for funds that will become direct awards; the current-supplier warning | `services/analytics/direct_award.py`, `repeat_purchase.py` |
| A running copy (30 Dec) | the ITML server, reached only through Teleport | `docs/runbooks/move-to-server.md` |

What we do not have:

- the tender's annexes, the buyer's ΕΕΕΣ file and the clarifications. These
  are on ΕΣΗΔΗΣ. ΚΗΜΔΗΣ gives us one PDF per act, and we have 70,392 such
  files;
- documents that buyers publish on their own websites. Municipalities often
  post the notice, templates and clarifications there too;
- a public page for anyone without a login;
- public access: the server copy is reachable only through Teleport;
- e-mail from the server: no SMTP server is set, so no alert or digest leaves
  it.

## Phase 0 — Make it dependable (before anything is sold)

Hermix's plainest advantage is that it runs every day. These items are
small, but everything in Phases 3–4 depends on them.

**0.1 A nightly update that survives a rate limit (M)**
- *Problem.* On 25 Dec, ΚΗΜΔΗΣ answered "rate limited" after two hours. The
  whole 16–25 Dec window was marked failed, and the cursor stayed at 15 Dec,
  although most days were already stored. The 22 Dec cycle ran 56 hours and
  never finished.
- *Build.*
  - Record progress per day inside a window, and resume from the first
    unfinished day.
  - On a 429, wait with growing pauses, honour Retry-After, and stop the
    source for the night after a limit, keeping what was done.
  - Put a time limit on the alert step and on search-index enrichment.
  - Raise an alarm (e-mail to the owner) when a cycle runs past 6 hours.
- *Tests.* A fake ΚΗΜΔΗΣ that returns 429 on day 4 of 7: days 1–3 are kept,
  the cursor moves to day 3, and the next run starts at day 4.
- *Done when* three nights in a row finish before 08:00 Athens time.
- *Status, 31 Dec 2026: built and tested.*
  - The scheduler runs a window one day at a time and moves the cursor after
    each day that went in, so a 429 on day 4 keeps days 1–3. A refusal from
    the source (429, 5xx, open circuit, lost connection) leaves its other
    jobs for the next night. Daily lookup budgets stay nightly across the
    day calls. Runs left `RUNNING` by a stopped program are closed.
  - The alert step read every workspace's rules again for each act (about
    1,200 database round trips per act with 118 workspaces). It now reads
    them once per day and enters only workspaces with a matching rule.
  - Search indexing that fails five times in a row is left to the nightly
    queue step. Four late steps that wait on outside services have time
    limits and their own connection. A cycle past 6 hours alerts the owner,
    naming the step.
  - Found on the live database: the ΚΗΜΔΗΣ cursor has stood at 15 Dec since
    the 16 Dec catch-up; the 16–25 Dec and 16–28 Dec windows each failed
    whole. The first night with this code continues from 16 Dec and keeps
    each day it gets.

**0.2 Fast pages (M)**
- *Targets.* The tender page under 3 s and the tender list under 2 s on a
  cold cache. Today they take 8.5 s and 6.3 s.
- Measure with the read-only `up.cjs` script, and fix the slowest queries
  first.
- *Status, 31 Dec 2026: built and tested.*
  - Measured on the server (before the fixes), through the Teleport tunnel:
    the tender list 2.8 s first and 1.6 s after; tender pages 2.7–3.4 s. The
    API alone: list 0.14–0.37 s; the verdict 0.9–2.1 s, of which three
    queries took about 1 s.
  - Fixed: the market's awards per month (all 978,000 rows of
    `process_rollups`) are kept until the nightly rebuild; competitors' wins
    and first wins from a buyer use a new index on the winner lists
    (migration 86) and only the companies needed; the tender page asks for
    the verdict together with the tender; the list waits for the saved
    profile instead of asking twice.

**0.3 A hosted copy (owner decision, then M)**
- *Partly done.* Since 30 Dec ProcIntel runs on the ITML server, reached only
  through a Teleport tunnel (`docs/runbooks/move-to-server.md`).
- *Still needed.* Public access with TLS and a domain. That is an owner
  decision. Phase 3.1 step 2 (the remote MCP server) and all of Phase 4 need
  it.

**0.4 One code version everywhere (S)**
- *Problem.* On 30 Dec the PC's containers ran three versions:
  - the nightly collector, which stores the verdicts, ran 20 Dec code;
  - the worker ran 21 Dec code;
  - the API, which serves the tender pages, ran newer code.

  So the tender list and the tender page used different odds.
- *Build.*
  - One deploy command builds every image from one commit and recreates
    every service.
  - `/health` shows the commit. An operator alert fires when two services
    disagree.
- *Tests.* A contract test that `/health` carries the commit, and a unit test
  of the mismatch check.
- *Status, 31 Dec 2026: built and tested.* `infra/server/deploy.sh` builds the
  five app images from one commit, recreates them, applies pending
  migrations with `--apply-migrations`, refuses while the nightly runs, and
  waits until every service reports the commit (`/health` for the API and
  the web, `service_versions`, migration 84, for the others). The
  maintenance service alerts when they differ on two checks in a row.

**0.5 Alerts that reach people, and backups (S, needs the owner's SMTP choice)**
- *Mail.* Set the SMTP server, then send one test alert and one digest. Until
  then nothing leaves the server.
- *Backups.* A nightly database dump and document sync to a second disk or
  site, kept 14 days, with a monthly restore test into a scratch database.
- *Done when* a restore test passes, and an alert e-mail arrives at the owner.

## Phase 1 — Better answers to "Can I bid?" and "Can I win?"

**1.1 Company facts register (M)**
- *Status, 30 Dec 2026: built.* Table `company_facts` (migration 80),
  "Στοιχεία εταιρείας" on the company profile, `/v1/company-facts`.
  ΓΕΜΗ, the filed accounts, ΚΗΜΔΗΣ contracts and the certificate library
  suggest facts; only confirmed ones count. The checks run on the verdict's
  checklist (`services/product/fact_check.py`), not in the reader, and
  decide only when every reading of the term agrees: registration, turnover
  with a stated amount, ISO certificates, guarantee limit and insurance.
  Only turnover can be "not met"; a lapsing certificate or a low bank limit
  stays open with the action.
- *Status, 30 Dec 2026 evening: built; deployed 30 Dec 19:05 UTC (57e1462).*
  - Thresholds set as a share of the contract value ("200% της εκτιμώμενης
    αξίας", "το διπλάσιο") are worked out from the notice's budget, before and
    after VAT. "Met" uses the highest reading. "Not met" needs the document to
    print the same figure the notice gives, because the base may be one lot,
    the offer or exclude options. On ITML's 46 turnover terms, 36 now get a
    worked-out limit (offline count, without the page check).
  - Staff (role, years of experience, studies) and reference projects (value,
    completion, share in a joint contract, public client) in the register,
    migration 82. On an experience or staff term the owner picks the facts
    that cover it, once (`fact_matches`). The same term, and later terms in the
    same words, are settled by that answer; the count, the period, the amount
    and the years are checked again each time. A term about "the subject of
    this contract" is reused only for the same buyer and CPV. Nothing makes
    these terms "not met".
  - Not built yet: what the company does not undertake, evidence documents,
    suggestions from uploaded documents.
- *Gap.* The reader says turnover, staff and insurance are unknown, so most
  terms come back "confirm". Hermix's qualification uses saved company facts.
- *Build.*
  - A "Στοιχεία εταιρείας" form in settings:
    - turnover for the last three years, prefilled from `company_financials`
      and marked with the year and source;
    - staff by role;
    - the largest guarantee the bank will issue;
    - insurance;
    - reference projects (client, public or private, value, dates, CPV).
      Public contracts from ΚΗΜΔΗΣ are prefilled; private ones are typed in.
    - what the company does not undertake.
    - certificates (ISO and others) with their number and expiry date;
      manufacturer authorisations; acceptance certificates for reference
      projects.
  - Table `tenant_company_facts` with a kind, year, value, source, an
    optional evidence document and an expiry date. Row-level security as on
    every tenant table.
  - Suggested facts (from ΓΕΜΗ, ΚΗΜΔΗΣ or an uploaded document) stay
    "suggested" until a person confirms them. Only confirmed facts decide a
    term.
  - The reader receives these facts. A term then becomes met, not met or
    "action required" (for example, a guarantee above the bank limit).
    Next to each result it shows:
    - the tender's page and quote;
    - the company fact and its evidence document;
    - the action to take.
  - A term is never marked met without a confirmed fact behind it.
  - A certificate that expires before the submission deadline counts as not
    met, with a warning.
- *Tests.* With facts present, a turnover term above the stated turnover
  comes back not met, one below comes back met, and a missing fact stays
  "confirm". A second workspace never sees the first one's facts.
- *Done when*, on ITML's 20 open IT tenders, the share of "confirm" terms
  falls by at least half against a baseline taken before the change, and the
  owner agrees with the new statuses on a sample of 20 terms.

**1.2 Partner finder: who can cover what I lack (L)**
- *Gap.* Many Greek tenders let a company rely on another firm's experience
  or capacity, or bid jointly. Today ProcIntel tells the owner a term is not
  met and stops there.
- *Build.* A partner panel on the tender page. For each experience,
  certificate, turnover or staff term that is not met or not confirmed, list
  companies that can show it:
  - *experience:* public contracts in the same CPV group, at or above the
    stated value, within the stated period (ΚΗΜΔΗΣ);
  - *certificates:* the ISO standard found on their website (web intel),
    marked "from the company's website, not verified";
  - *turnover:* filed statements, where we have them;
  - active in ΓΕΜΗ; legal entities only, no sole traders;
  - ranked first by having bid jointly before (joint awards in
    `act_parties`), then by closeness of the work to the tender;
  - flagged when the company is also a likely direct rival on this tender.
    It is still shown, because the owner decides.
- The panel shows whether the notice allows joint bids, a key fact the
  reader already returns.
- Every candidate links to the contracts that prove the claim.
- Labels from 1.3 apply: a company marked "partner" comes first, and one
  marked "avoid" is hidden.
- *Tests.* A fixture tender needing two IT contracts of at least €100,000 in
  three years:
  - companies that meet it are returned, with the contracts as evidence;
  - sole traders and companies dissolved in ΓΕΜΗ are left out;
  - a company with one contract of €90,000 is not returned.
- *Done when*, for 10 tenders where ITML lacks experience, each has at least
  5 candidates, and the owner finds most of them credible.

**1.3 Labels for companies and buyers (S)**
- Client, partner, competitor, avoid, plus custom labels. Use the existing
  `tags` / `tag_links` with `object_type` COMPANY or BUYER.
- Shown on company and buyer pages, in competitor lists, in head-to-head and
  in the partner finder.
- "My competitors" leaves out companies labelled partner.
- *Tests.* Labels are per workspace, and filters respect them.

**1.4 Changes to tracked tenders reach the owner the same night (S)**
- Check that every new act in a tracked tender's process raises an alert in
  the cycle that stores it: amendment, extension, cancellation, new deadline,
  award. Close any gap found.
- Add "deadline moved" as its own event with the old and new date.
- *Tests.* A fixture amendment that moves the deadline produces one alert
  with both dates. A second, identical run produces none.
- *Status, 31 Dec 2026: built and tested.* Tenders on the watch list and in
  bid folders are checked each night after all sources (migration 85). The
  first check records what is there; later ones alert each new act: notice
  change, extension, cancellation, award, and "the deadline moved from A to
  B" as one alert. The alert rule is made by ProcIntel per user and cannot
  be edited into a broader one.

**1.5 Which combination of lots can we bid for? (M, needs 1.1)**
- *Status: deployed 30 Dec 2026 22:06 UTC (50e5fb6).*
  - The reader lists the lots with their values, kept only when the cited
    page prints them, and the most lots one bidder may offer for. For each
    turnover, guarantee and insurance term it says how the amount follows
    the lots chosen: the same amount, a share of the chosen lots' value, or
    an amount per lot (added up, or nothing said). It also says which lots a
    term is about.
  - `services/product/lots.py` checks every combination (all of them up to
    10 lots; with more, each lot alone and all together) with the same
    turnover and bank-limit checks as 1.1. It decides only when every reading
    agrees. Per-lot amounts count as added up for "not met" only when the
    term says so ("αθροιστικά"). A share without a VAT basis is checked
    against both values.
  - For the tender as a whole, a money term is met when some combination
    meets every such term. It is not met only when it fails for each lot on
    its own; otherwise it stays to confirm.
  - Shown on the tender page under the reading as "Τμήματα": the sentence
    ("Μπορείτε να διεκδικήσετε: Τμήμα 1 ή Τμήμα 2, όχι και τα δύο") and a
    table of the combinations with why each fails. The sentence is also in
    the "Can I bid?" answer.
  - Differences from the plan:
    - The guarantee never fails a combination. As in 1.1, a low bank limit
      stays open with the action (raise the limit). In the fixture, A+B fails
      on turnover, and the guarantee is open.
    - A tender with one lot shows no lot table.
    - The table is on the tender page, not on the decision desk.
  - Not built: whether a combined guarantee is allowed; staff hours per lot.
  - Readings from before this change have no lot list. A reading whose own
    summary says the tender has several lots is read once more the next time
    the tender is opened or read ahead. On 30 Dec that was 10 of 82 readings,
    about $0.03 each.
  - Checked on the 10 real multi-lot tenders (30 Dec, read-only, about $0.60
    for two passes). The first pass showed four causes, all fixed before the
    second:
    - the model often writes one term per lot; such terms are now taken
      together per kind;
    - it labels "100% του προϋπολογισμού του τμήματος" as no rule; the wording
      now sets the rule;
    - lot values printed on another page than the one cited were dropped; any
      page read now counts;
    - "150% της αξίας … ήτοι τουλάχιστον 240.000 €": a printed figure below the
      share now counts as the lenient reading, so it never gives a wrong "not
      met".
  - Second pass: the relation was read correctly in 9 of 10. The tenth listed
    no lots. Amounts could be worked out for every money term in 5 of the 9.
    In 2 others the lot values are not on the pages read (about 30 of 230–260),
    so those terms stay "confirm". One tender has no money terms. In 4750ad65 the
    two lots' guarantee comes to 264.624 €, the total the document prints.
- *Gap.* Many multi-lot tenders set thresholds against the lots a company
  chooses. An example is the Municipality of Patras Microsoft 365 tender (Oct
  2026): average turnover of at least twice the net value of the selected
  lots, and a guarantee per lot. Each lot can pass on its own while the pair
  fails. Today the reader stores a threshold as text and the decision desk
  takes one threshold per lot. Nothing adds the lots up.
- *Build.*
  - The reader also returns how each financial term relates to the lots: a
    fixed amount, a multiple of the selected lots' value, or a share of it.
    It also returns whether a combined guarantee is allowed.
  - The decision desk lists every lot combination the company qualifies for,
    using the confirmed facts from 1.1: turnover, guarantee capacity and
    staff hours. For each failing combination it says why.
  - Shown on the tender page as "Μπορείτε να διεκδικήσετε: Τμήμα Α ή Τμήμα Β,
    όχι και τα δύο".
- *Tests.*
  - Fixture: lots A €30,000 and B €10,000, turnover rule 2 × the selected
    lots, a 2% guarantee each, a company with €70,000 turnover and €700
    guarantee capacity. A passes, B passes, A+B fails on both turnover and
    guarantee.
  - A fixed-amount rule ignores the selection.
  - A tender with one lot gives one row.
- *Done when* the relation is read correctly in at least 9 of 10 real
  multi-lot tenders, checked by hand against the documents.

**1.6 Invitation status where the owner sees it (S)**
- *Status: deployed 30 Dec 2026 22:06 UTC (50e5fb6).*
  - Table `tender_marks` (migration 83): the owner's answer per tender and
    workspace, insert-only, bound to the notice version like the desk's access
    review. It needs no bid workspace. The later answer wins between the desk
    and the marks (shared sequence). A new document makes the answer lapse,
    and the page asks again.
  - "Σας ζήτησε ο φορέας προσφορά;" on the tender page and in the tender list
    (Ναι / Όχι / Δεν ξέρω ακόμη), with a "Πρόσκληση" filter in the list.
    `/v1/tender-marks/{id}/invitation`.
  - Invited: a likely direct award becomes Go (`INVITED`), subject to the
    readiness checks. Not invited: Skip (`NOT_INVITED`). The stored verdict is
    decided again at once, so the list changes without waiting for the night.
- *Gap.* On 30 Dec, 158 of ITML's 300 verdicts were "Check the invitation".
  Their reasons were `LIKELY_DIRECT_AWARD` (131), `CURRENT_SUPPLIER` (20)
  and `VERIFY_INVITATION` (7).
- *Exists.* The decision desk already records an access review, stored in
  the bid journal and used by the verdict:
  - for an invitation, a framework or a joint bid;
  - as confirmed, refused or unknown (`AccessReview` in
    `services/product/notices.py`).

  Confirmed lets the verdict go on. Refused gives Skip (`NOT_INVITED`).
  However, it can only be reached inside a bid workspace.
- *Build.*
  - The same control on the tender page and as a quick action in the tender
    list: invited / not invited / unknown.
  - A filter for it in the list.
- *Tests.*
  - The list control writes the same journal entry as the desk.
  - Each state gives the expected verdict, and a change invalidates the
    stored verdict.
  - A second workspace does not see the first one's status.

**1.7 Four assessments on the tender page, and an override for "closed" (S)**
- *Status: the override and the wording are deployed (30 Dec 2026 22:06 UTC,
  50e5fb6). The four lines are not built.*
  - The owner chose to keep the Skip with an override (decision 9).
  - A Skip measured on the odds (`CLOSED_TO_NEWCOMERS`, `SAME_WINNER`,
    `CURRENT_SUPPLIER`) can be overridden on the tender page with a reason of
    10–500 characters ("Έχω σαφές πλεονέκτημα"). The verdict becomes Go with
    low certainty (`OWNER_OVERRIDE`), and still asks for the invitation on a
    direct award. A Skip based on facts (deadline, cancelled, not invited,
    cost) cannot be overridden. The override can be withdrawn.
  - Overrides are kept in `tender_marks`. The decision desk counts the bids
    and wins made against the odds ("Παρά την εκτίμηση").
  - The odds sentences say "εταιρείες νέες για τον φορέα, όλες μαζί".
- *Why.* The review points out that newcomer odds are a rate for newcomers as
  a group, not the company's own chance. The code already treats them that
  way (`services/analytics/odds.py`), and own odds wait for 60 outcomes. The
  page should say so plainly.
- *Build.*
  - Above the seven answers, four lines, each with its own status:
    - **Eligibility:** may we take part, and do we qualify (1.1, 1.5)?
    - **Competitiveness:** how often newcomers win here, and who holds the
      buyer?
    - **Profitability:** what a win leaves against the cost of the bid?
    - **Readiness:** can we prepare a compliant offer in time?
  - The odds sentence says "εταιρείες νέες για τον φορέα, όλες μαζί".
  - The `CLOSED_TO_NEWCOMERS` Skip stays, because it is measured. In the
    check on 2,000 past tenders in `docs/architecture/verdict.md`, newcomers
    won 4.2% of the 934 marked Skip, and 2.5% of the direct awards. It becomes
    "Skip, unless you have a clear edge" with an override. The override needs
    a reason and is written to the bid journal, so its outcome counts towards
    the company's own odds.
- *Tests.* An override changes the list's verdict and is recorded with its
  reason. Without an override the verdict is unchanged.

**1.8 Direct-award opportunities for sales (M)**
- *Why.* About 84% of Greek awards are direct (`docs/architecture/verdict.md`). They
  never appear as open tenders, and a sales team can act on them earlier than
  a tender desk.
- *Build.* A page that ranks public bodies for the company's CPVs by:
  - how often they buy this work by direct award, and the amounts;
  - how often they used a supplier new to them (measured as in
    `direct_award.py`);
  - requests for funds approved recently;
  - the current supplier, legal entities only;
  - whether the next one is likely to stay with the current supplier (the
    existing repeat rules).
- Wording stays a plain business list: no claims about relationships, and
  no buyer staff names.
- *Tests.* The ranking follows the measured figures on a fixture. Sole
  traders are not named. Another workspace's interest is never shown.

**1.9 Amendment impact (M now; L once the documents come)**
- *Gap.* The review found real cases:
  - a pricing template naming the wrong municipality;
  - a clarification correcting 700 Gbps to 700 Mbps;
  - a registry deadline of midnight against a signed extension at 10:00.

  A deadline alert (1.4) does not say what else changed.
- *Build, step 1 (documents we have).*
  - When a tracked tender gets a new act with a document, the reader reads it
    again.
  - ProcIntel compares the requirements, guarantees, deadline and lots with
    the earlier reading.
  - A change report: what changed, the old and new quotes with pages, and
    what it affects. Affected items are reopened:
    - checklist rows, approvals and answers;
    - the verdict;
    - the lot combinations (1.5).
  - A deadline that differs between the registry and a signed document is
    flagged, and both values are shown.
- *Build, step 2.* The same for clarifications and annexes once 5.2 brings
  them in (ΕΣΗΔΗΣ or the buyer's website).
- *Tests.*
  - A fixture amendment that raises the turnover threshold reopens the
    eligibility result, quoting both pages.
  - An unchanged re-read reports nothing.
- *Done when* no critical change is missed in a test set of 20 amended
  tenders, compared by hand.

## Phase 2 — Preparing the bid (Hermix Studio, the Greek way)

**2.1 Requirements matrix and submission checklist (M)**
- From the reading (terms with page and quote), one action fills
  `bid_requirements`: one row per term, with an owner, an evidence document
  and a status.
- The AI also lists the documents the notice asks for, each with its page:
  ΕΕΕΣ, participation guarantee, technical offer, financial offer,
  certificates, and so on. These become a checklist in the bid workspace.
- Each row is traced from the requirement to its evidence (1.1), to the
  answer in the draft, to the file submitted.
- An approval on a row reopens when its requirement changes (1.9). Tasks that
  depend on it move with a changed deadline.
- Export the matrix and the checklist to Excel and Word.
- *Tests.* From a stored reading, the matrix has one row per term with its
  page. Re-running keeps the user's edits and adds only new terms. A changed
  requirement reopens its approval.
- *Done when* the owner prepares one real ITML bid with it.

**2.2 ΕΕΕΣ (ESPD) prefill (L, starts with a 2-day spike)**
- *How it works in Greece.* The buyer posts `espd-request.xml` and a PDF on
  ΕΣΗΔΗΣ. The company fills in its answer in the Promitheus ESPDint service
  (espdint.eprocurement.gov.gr) and submits it signed.
- *Spike.*
  - Which ESPD-EDM version does ESPDint accept for an imported response?
  - Does an imported response keep every answer?
  - Validate against the official ESPD-EDM schema and rules.
  - Use 3 real request files that the owner downloads from ΕΣΗΔΗΣ.
- *Build.*
  - The user uploads the request XML in the bid workspace.
  - ProcIntel reads its criteria and fills the company's part:
    - name, ΑΦΜ, ΓΕΜΗ number, address and SME status, from ΓΕΜΗ;
    - representatives, typed in by the user and never taken from ΓΕΜΗ
      persons;
    - selection answers (turnover, references, certificates), from the
      facts register (1.1).
  - Exclusion grounds are shown with no answer chosen. The user must answer
    each one.
  - Output: `espd-response.xml` to import into ESPDint, plus a readable PDF
    preview. The user checks, exports and signs it there.
- *Tests.*
  - The three requests round-trip into responses that pass schema
    validation.
  - An unanswered exclusion ground blocks the export.
  - Workspace isolation holds.
- *Done when* one response for a real tender imports into ESPDint with
  every answer intact.

**2.3 Check the draft against the requirements (M)**
- For a proposal in `proposal_sections`, check each bid requirement:
  - addressed, partly addressed or missing;
  - the section and sentence that addresses it, with the quote checked in
    code.
- Shown in the bid workspace. The bid cannot be marked ready until every
  "missing" is resolved or dismissed with a reason.
- Also reviews the draft against the notice's published award criteria and
  weights (the decision desk already stores them): where the draft answers
  each criterion and what evidence backs it. It is labelled a review, not a
  forecast of the evaluators' score.
- *Tests.*
  - A draft that omits one term returns that term as missing.
  - A quote not found in the draft is rejected, not shown.

**2.4 Clarification questions (S)**
- *Reader change.* The reader also marks terms that are unclear or that
  contradict another page, with both quotes.
- ProcIntel drafts the questions in formal Greek, citing pages.
- It shows the last date for questions as the notice states it. A computed
  date is used only after the owner checks the rule against Ν. 4412/2016.
- The user submits the questions in ΕΣΗΔΗΣ.
- *Tests.* A fixture with two contradicting terms produces one question that
  quotes both.

**2.5 Bid simulator (partly exists; M)**
- *Exists.* The cost of an offer, what a win leaves, the "1 in N" break-even
  Skip, the price check, lot prices and the decision desk's price scenarios.
- *Add.*
  - Delivery cost entered or estimated per lot.
  - Financing and guarantee fees over the contract's payment pattern, using
    the buyer's measured payment delay.
  - The minimum price that still makes a profit.
  - Cash needed before the first payment.
  - The staff hours needed against the hours the company has.
  - Partial awards: each lot combination from 1.5.
- Show it next to the financial-offer row of the checklist, so the price is
  set where the bid is assembled.
- *Tests.*
  - A fixture with a €100,000 offer, €84,000 delivery cost, €1,000 financing
    and €3,000 bid cost: €15,000 left and a 20% break-even, matching the
    existing `bid_cost.py` rule.
  - A slower-paying buyer raises the financing cost.

**2.6 Submission check before upload (L, needs 2.1)**
- The user uploads the prepared offer files in the bid workspace. ProcIntel
  reports blocking issues, warnings and passed checks:
  - documents on the checklist that are missing;
  - certificates that have expired or name another company (1.1);
  - files without a visible signature;
  - sums in the financial offer, and prices above the ceiling;
  - prices appearing in technical files where the notice forbids it;
  - a missing ΕΕΕΣ per lot;
  - the wrong buyer or company details;
  - amendments not addressed (1.9).
- Every finding gives the file, the page and the quote, checked in code.
- Uploaded offers stay in the workspace, and the AI is called with
  `store: false`.
- *Tests.* A fixture offer with a missing document, an expired certificate
  and a price in the technical file gives three blocking issues. A clean one
  gives none.

**2.7 Approved answers with an owner and an expiry (S)**
- The answer library gets an owner, supporting documents and a review date
  for each answer. An answer past its date is flagged before reuse.
- *Tests.* An expired answer is flagged, and a reviewed one is not.

## Phase 3 — Reach the owner where they already work

**3.1 ProcIntel in ChatGPT, Claude and Copilot (MCP) (M, then L)**
- *Step 1, no hosting needed (M).*
  - A local MCP server over stdio in `apps/mcp/`. It calls the REST API with
    a read-scoped API key.
  - Tools:
    - the 15 chat tools;
    - `tender_verdict`, the bid/skip verdict with reasons;
    - `can_i_bid`, the stored reading;
    - `find_partners`, from 1.2, when built.
  - Every answer carries links to the ProcIntel page and the source of each
    number.
  - Works in Claude Desktop and Claude Code on the owner's PC.
- *Step 2, after 0.3 (L).*
  - The same tools over Streamable HTTP. Sign-in by OAuth through Keycloak,
    so each user sees only their own workspace.
  - Rate limits per user, and each call written to `audit_log`.
  - Before building, check what ChatGPT, Claude and Copilot currently
    require of a remote connector, such as client registration and scopes.
    These change often.
- *Tests.*
  - Contract tests on every tool's input and output schema.
  - Integration: a tool returns the same figures as the matching API
    endpoint.
  - A read-scoped key cannot write.
  - One workspace's key never sees another's pipeline or facts.
- *Done when* the owner uses it for a week from Claude Desktop and the
  answers match the pages.

**3.2 Pipeline board (M)**
- Columns by stage, using the existing stages and history.
- Cards show the deadline, verdict, value and the person assigned. Filter by
  person and deadline.
- Moving a card has a menu alternative to dragging (WCAG 2.2, 2.5.7), and
  every move is written to the history.
- *Tests.*
  - A stage change through the API writes one history row.
  - axe passes; a keyboard walk reaches every card and its menu.

**3.3 Calendar and calendar feed (M)**
- One calendar with:
  - submission deadlines of tracked tenders;
  - last dates for questions (2.4);
  - bid reminders;
  - coming-up expected periods, shown as ranges and never taken from
    contract end dates.
- A private iCalendar link per user for Outlook or Google, which can be
  revoked.
- *Tests.*
  - The feed holds only the user's workspace items.
  - A revoked link returns 404.
  - A moved deadline (1.4) moves the event.

**3.4 Team digest (S)**
- A morning e-mail of yesterday's team activity: stage moves, comments, new
  labels, bid decisions. Built from the pipeline history, bid comments and
  `audit_log`.
- Each user can turn it off. Nothing is sent when there was no activity.
- *Tests.* One digest per user per day. No item from another workspace.

## Phase 4 — Selling in Greece

**4.1 Public tender pages (L, needs 0.3)**
- One page per open Greek tender, with:
  - title, buyer, value, deadline, CPV, region;
  - a short AI summary with page references;
  - "who usually wins at this buyer", naming legal entities only;
  - a link to the ΚΗΜΔΗΣ source, with the CC-BY 4.0 attribution.
- The verdict, the reading and the partner panel need a free account.
- No buyer staff names or e-mails.
- `sitemap.xml` and robots rules. A page stops being indexed 30 days after
  its deadline.
- *Tests.*
  - Pages render without a login and hold no personal fields.
  - A closed tender gets `noindex` after 30 days.
  - The sitemap lists only open tenders.

**4.2 Trial in five minutes (M)**
- Provisioning, the 14-day trial and onboarding suggestions exist. Tie them
  into one flow:
  1. The user enters the ΑΦΜ.
  2. ProcIntel finds the company in ΓΕΜΗ and suggests CPVs from its ΚΑΔ and
     past contracts.
  3. The first verdict list appears.
- No card for the trial.
- *Done when* a new company reaches its first verdict list in under five
  minutes, timed with a test ΑΦΜ.

**4.3 Help, guides and a monthly market letter (M)**
- One Greek guide for each of the seven questions.
- A monthly e-mail per workspace, generated from data: new tenders, winners
  and price movements in its CPVs and regions. Every figure links to its
  page.

**4.4 Pricing (owner decision)**
- Today: per workspace, €99 or €349 a month.
- Hermix: €160 or €360 per user per month, with caps such as 10 analyses a
  month on its cheapest plan.
- Greek competitors (30 Dec):
  - GOVADI: free (2 CPVs, 2 fit reports a month), €300 a year, €900 a year,
    or Enterprise on request. Per company, billed yearly.
  - TenderPro: €40 a month or €360 a year.
  - Diavgis: a free API key.
- ProcIntel at €1,188–4,188 a year has to justify the gap with what the others
  lack (see "Greek competitors" above), or price closer to them.
- Decide per-workspace or per-user pricing, and whether plans have caps.

## Phase 5 — Beyond the Greek portals, still for Greek companies

**5.1 EU institutions and EU funding calls (M)**
- Tenders of the EU institutions and calls of the EU Funding & Tenders
  portal, through their public search service, after checking its terms.
- Shown in the Europe view as "not scored", because the verdict is
  calibrated on Greek data only.

**5.2 Annexes and clarifications from ΕΣΗΔΗΣ and buyers' websites (spike, then M)**
- Check the terms and robots rules of the public ΕΣΗΔΗΣ pages.
- If allowed, fetch annexes (including `espd-request.xml`) and
  clarifications for tracked tenders only.
- If not allowed, let users upload files or forward them by e-mail to a
  tender's address in ProcIntel.
- *Buyers' own websites.* Many municipalities also post the notice, the
  templates and the clarifications on their own site. Examples are Patras
  and Skydra, October 2026.
  - For tracked tenders, find the buyer's page from the notice's references.
  - Respect robots.txt, the site's terms and rate limits, and use the
    ProcIntelBot user agent.
  - Store the files as documents of the tender.
- This item feeds amendment impact (1.9, step 2), the ΕΕΕΣ prefill (2.2) and
  the submission check (2.6), so it moves earlier in the order below.

**5.3 Cyprus and an English interface (later)**
- Cyprus's eProcurement system is the natural next market: Greek language,
  same pages. Its data access needs checking first.
- An English interface for foreign firms bidding in Greece.

## Order and size

S = 1–2 days, M = 3–5 days, L = 6–10 days of focused work, tests included.
These are estimates.

Order as of 30 Dec. Dependability first, then what the 20-tender test needs,
then documents and bid preparation.

| # | Item | Needs | Size |
|---|---|---|---|
| 0.4 | One code version everywhere | — | S |
| 0.5 | Alerts that reach people, and backups | owner's SMTP choice | S |
| 0.1 | Nightly update survives rate limits | — | M |
| 0.2 | Fast pages | — | M |
| 1.1 | Company facts register | — | M |
| 1.5 | Lot combinations | 1.1 | M |
| 1.6 | Invitation status for direct awards | — | S |
| 1.7 | Four assessments and the "closed" override | — | S |
| 1.4 | Changes to tracked tenders | — | S |
| 1.3 | Labels for companies and buyers | — | S |
| 1.2 | Partner finder | 1.1, 1.3 | L |
| 1.8 | Direct-award opportunities for sales | — | M |
| 5.2 | ΕΣΗΔΗΣ and buyers' websites (spike first) | owner decision | M |
| 1.9 | Amendment impact | 1.4; step 2 needs 5.2 | M, then L |
| 2.1 | Requirements matrix and checklist | 1.1 | M |
| 2.5 | Bid simulator | 1.5 | M |
| 2.3 | Draft check | 2.1 | M |
| 2.4 | Clarification questions | 2.1 | S |
| 2.7 | Approved answers with an owner and expiry | — | S |
| 2.6 | Submission check before upload | 2.1, 1.9 | L |
| 2.2 | ΕΕΕΣ prefill | 1.1, spike, owner's sample files | L |
| 3.1a | Local MCP connector | — | M |
| 3.2 | Pipeline board | — | M |
| 3.3 | Calendar and feed | 1.4, 2.4 | M |
| 3.4 | Team digest | 1.3 | S |
| 0.3 | Public access to the server copy | owner decision | M |
| 3.1b | Remote MCP connector | 0.3 | L |
| 4.1 | Public tender pages | 0.3 | L |
| 4.2 | Trial in five minutes | 0.3 | M |
| 4.3 | Guides and market letter | 0.3 | M |
| 5.1, 5.3 | EU calls, Cyprus and English | 0.3 | later |

GOVADI and Diavgis already offer MCP connectors, so 3.1 no longer sets
ProcIntel apart. It is still worth having.

Checkpoints with the owner:

- **A, after 0.4–1.7 and 1.4.** The 20-tender test, now with company facts,
  lot combinations and invitation status.
- **B, after 1.2, 1.8 and 1.9.** 20 amended tenders with no critical change
  missed; the owner finds most partner candidates credible.
- **C, after 2.1–2.6.** Prepare one real ITML bid in ProcIntel and run the
  submission check on it.
- **D, after 3.1a.** A week of use from Claude Desktop.
- **E, after Phase 4.** The first outside company on a trial.

## How we will know ProcIntel is the best in Greece

Adapted from the 30 Dec review. Each target gets a baseline before the work
starts.

| Measure | Target | How it is measured |
|---|---|---|
| Relevant open tenders found | ≥ 95% | over a month, against the ΚΗΜΔΗΣ notices in the profile's CPVs and regions, plus 50 tenders found by hand elsewhere (TED, buyers' sites) |
| Terms left as "confirm" | at least halved | ITML's 20 open IT tenders, before and after 1.1 |
| Terms marked met without evidence | 0 | every test set |
| Critical amendments missed | 0 | 20 amended tenders, compared by hand (1.9) |
| Time to a first assessment | 30% less | the owner times 10 tenders before and after |
| Verdict accuracy | published | `/help#figures`, renewed by the nightly cycle, as now |
| Tender page / tender list, 95th percentile | < 3 s / < 2 s | `up.cjs`, cold cache |

The test set starts with the owner's 20 reviewed tenders (lots counted
separately). It then grows to at least 100 fresh lots across several
companies and sectors.

## Decisions the owner needs to make

1. Public access: the server copy runs since 30 Dec, reachable only through
   Teleport. Decide the domain and TLS, and what may be reachable without
   Teleport. This blocks 3.1b and Phase 4.
2. Pricing: per workspace or per user, and caps (4.4). The competitors'
   published prices are GOVADI €300 or €900 a year per company and TenderPro
   €360 a year, against ProcIntel's €99 or €349 a month.
3. Appeals (προδικαστική προσφυγή): Hermix drafts them. We leave them out
   unless a lawyer reviews a template and the deadline rules. Include or not?
4. ΕΣΗΔΗΣ: fetch, only if its terms allow, or upload only (5.2).
5. EU tenders and funding calls (5.1): how much they matter for ITML.
6. Sample files: three `espd-request.xml` files from real ΕΣΗΔΗΣ tenders,
   for the 2.2 spike.
7. The SMTP server for alerts and digests (0.5).
8. Buyers' own websites: fetch the files of tracked tenders, within robots.txt
   and site terms (5.2)?
9. The "closed to newcomers" Skip: keep it with an override, as 1.7
   proposes, or show it as Consider. *Decided 30 Dec 2026: keep it, with the
   override.*

## What we deliberately do not copy

- Win-rate claims that are not measured. Ours stay on /help#figures.
- AI fit scores without a published accuracy. GOVADI shows a 0–100 score
  and states no validation; ours stays measured.
- Removing the measured "closed to newcomers" Skip, which the 30 Dec review
  suggested. It stays, with an override (1.7).
- Re-tender forecasts from contract end dates. Our measurements show they
  fail for Greece.
- Caps such as "10 analyses a month". Readings run ahead of time and cost
  little.
- E-mail as the only alert channel.
