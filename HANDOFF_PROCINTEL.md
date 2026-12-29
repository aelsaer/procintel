## 28 December — logging and operator alerts (built, not deployed)

Asked for: "a proper logging mechanism". Before this, the Python services had
no log setup: there were 116 `print` calls, no levels, and errors weren't tied
to requests. Docker logs had no size limit, and nothing told anyone when a
nightly step failed or the database was down. The guide is
[docs/runbooks/logging-and-alerts.md](docs/runbooks/logging-and-alerts.md).

- **One format:** [packages/observability/logs.py](packages/observability/logs.py)
  writes one JSON line per record, with time, level, service, logger, request
  ID, tenant and fields. Secrets are hidden. The API, scheduler, worker and
  maintenance service all use it.
- **API:** each request writes one line with its request ID (health checks and
  metrics are not logged). An unhandled error is logged with its traceback,
  and the caller gets a 500 with the request ID. Readiness logs only when the
  database goes down or comes back.
- **Audit bug fixed:** the request-level audit in `apps/api/main.py` had never
  stored a row since 31 July. The `audit_log` table definition in
  `packages/domain/tables.py` lacked `request_id` and `outcome`, and its
  `ip_address` was typed as text instead of INET. Every insert failed, and the
  error was swallowed. Failures are logged now.
- **Scheduler:** each step and each source download writes start and finish
  lines with durations. Enrichment writes a progress line every 5 minutes.
  The cycle ends with a summary line, and failed steps are e-mailed to the
  operator ([services/alerts/ops_alerts.py](services/alerts/ops_alerts.py)).
- **Worker and maintenance:** repeated loop failures are throttled to one line
  per 10 minutes. Maintenance no longer crash-loops when Postgres is down. It
  alerts after 3 failed cycles and sends the all-clear when the database is
  back.
- **Compose:** both files cap Docker logs at 5 × 20 MB per container and pass
  the new log and alert settings. These take effect only when the containers
  are recreated.
- **E-mail:** not configured here, because `SMTP_HOST` is empty. Alerts are
  logged only until `PROCINTEL_OPS_ALERT_EMAIL` and the `SMTP_*` settings are
  filled in.

**Not deployed.** The running containers still run `393ff38`. Deploying needs
new images and a restart of api, job-worker, platform-maintenance and the
scheduler (between cycles). The branch also contains the 27 December decision
desk, so the rollout includes migrations 77–79.

## 28 December — the 27 December work is committed and pushed

The decision desk and UX work from 27 December is commit `9073e1a` on
`bid-intelligence-dec-2026`, pushed to GitHub as a backup. Before the commit,
1,077 unit and contract tests, TypeScript and ESLint passed. Migrations 77–79
are still **not** applied to the live database, and the running API, web app
and worker still run `393ff38`. Rolling it out needs a separate approval.

## Resume here · 27 December 2026 · after the UX review

The ProcIntel working tree contains the local decision and UX changes on
`bid-intelligence-dec-2026`. The [desk guide](docs/architecture/decision-desk.md)
describes the workflow. On this workstation the
[verification checklist](../reports/procintel-review-2026-12-27/ProcIntel-UX-verification.md)
and [before and after views](../reports/procintel-review-2026-12-27/ProcIntel-UX-changes.pdf)
record the results. No evaluator, live database, deployment or remote changes.

Next, observe the team on the private 20-tender pilot and compare large
supplier timings at representative load. The isolated test showed that query
plans changed markedly after refreshing table statistics. Check the actual
plan and statistics before proposing any production operation. Drafts live
only on the current tender page. Save before closing it. The URL restores
the tab and lot. Preserve the existing local changes and untracked files.

## Resume here · 27 December 2026 · after the coverage audit

The local branch is `bid-intelligence-dec-2026` over `393ff38`. Changes
are in the working tree including untracked files. No push, serving database
migration or live service restart took place. Grinding and the evaluator
were left alone. Local testing remains the selected environment.

The [updated desk guide](docs/architecture/decision-desk.md) covers migrations
77–79, personal evidence, company history, scenario selection, partial awards,
retractions, the reviewed network and the internal ZIP. On this workstation the
[verification report](../reports/procintel-review-2026-12-27/ProcIntel-fix-verification.md)
links the original audit, new synthetic observations and remaining work.

**Final local checks** · 1,076 unit and contract tests, 48 selected database
and API integration cases and two Playwright flows on desktop and mobile
passed. Eight document and alert cases passed again after fixture isolation
fixes. The web production build, TypeScript, ESLint, Ruff and diff checks
passed. Bandit reported seven low-confidence B608 warnings in SQL composition
in the new modules. The reviewed fragments use internal fixed aliases or
explicit allowlists. User-supplied values use bound parameters.
The temporary API, Next server and disposable PostGIS instance were stopped.

**Next validation** · Use the private owner-reviewed pilot described in the
guide. Check missed requirements and false exclusions on 20 representative
lots, verify one municipality’s role and control paths against original
records, measure source recovery and latency, and capture prospective
company choices and receipts. The comparison script is
`scripts/decision_pilot.py`. Real personal odds, causal political inferences,
complete supplier coverage and a win-rate increase have not been established.
The ZIP remains an internal review artifact. Original files, signature
verification, ΕΕΕΣ and official submission still require a human.

### Previous pilot checkpoint · 27 December 2026

Branch `bid-intelligence-dec-2026`, local working tree. The eight-step pilot
is in this repository. No deployment, push, change to Grinding or migration
of a serving database was performed. Earlier handoff sections describe older
snapshots. See [the decision desk guide](docs/architecture/decision-desk.md)
for exact inputs, denominators, safeguards and test instructions.

- The opportunity list separates early leads. Every positive decision path
  checks preparation time, eligibility and gaps. Migrations 77–79 update
  cached recommendations, store the private journal and invalidate advice.
- Open **Προσφορά → Απόφαση ανά τμήμα** in a bid workspace with a company
  ΑΦΜ. Record capabilities, reviews, published weights, price scenarios,
  competitor observations, dated roles, public events, receipts and results.
  Use the lot assessment for the current scenario. Follow network nodes to
  the dated evidence. Names alone do not link people. Public events and
  relationships are excluded from the company forecast.
- Preflight checks the approved answers, cited requirements, pricing and
  human confirmations. Download the internal DOCX and JSON review ZIP.
  The actual annexes, signatures and official filing remain external.
- The model code passed synthetic chronological validation and abstention
  tests. There was no qualifying real company outcome history for training.
  Do not advertise validated win rates or a measured lift. The default
  minimum is 60 independent resolved processes with matching price and
  partner scenarios saved before submission. Further validation gates apply.

**Verified locally** on a disposable PostGIS 16 database with the tracked
runner through migration 79. The database, temporary API and web server were
stopped after testing. No new live-data checks were run.

- 1,067 unit and contract tests passed with database environment variables
  unset and local sockets available. The restricted sandbox run stalled on
  local I/O and was terminated after the successful rerun.
- 17 database tests passed across the desk, verdict, bid costs, signals,
  head-to-head, rollups, reading, row-level security and unit price suites.
  They include real API requests, role isolation, cache invalidation,
  event windows, package download and stale approval rejection.
- TypeScript, ESLint, production Next.js build using webpack, Ruff,
  compile checks and Bandit on the new modules passed. Desktop and mobile
  Playwright both saved a scenario, calculated an assessment, checked
  preflight and traversed a sourced link using the isolated API.

**Next pilot milestone** is a separately authorized rollout. Apply migrations
77–79 with matching API, web and worker versions, then refresh scores.
Validate coverage of the specific buyers, bidder records, registry snapshots
and official signatures of interest. Record real decisions prospectively.
The selected tests do not establish production data completeness, external
service availability or forecast accuracy for an individual company.

---

# ProcIntel handoff — 1 December 2026

## Correction — which database is live (16 December, read first)

The sections below from 1 December say the app runs on `procintel`
(migration 44). It does not. The api, job-worker and platform-maintenance
containers (created 1 December) use `procintel_candidate_20260807`
(`POSTGRES_DB` in `infra/docker/.env`), at migration 62, measured 16 December:

- 529,564 acts and 296,164 source records, crawled to 23 August;
- 118 tenants, 119 users and 47,092 documents;
- ΓΕΜΗ records for 6,138 of 7,698 winners.

The 1 December backup and the candidate `procintel_candidate_20261201` were made
from the older `procintel`: 104 tenants, 2,015 documents, 260 ΓΕΜΗ records.
Switching the app to that candidate would lose workspaces, users, documents and
ΓΕΜΗ data. The 1 December measurements ("3% of contracts name a supplier")
describe `procintel`; the live database has 13–15%.

## 25 December — cleanup in the live database (approved)

- The 18 "test rule" alert rules of the "Test Tenant" workspaces are switched
  off (`is_active = false`). They wrote 265k of the 272k alerts of the last
  four days. Their ids are in the session scratchpad (`cleanup/test_rule_ids.txt`);
  turning them back on is one UPDATE. The other test rules stay on (about 4k
  alerts in four days).
- 43 revoked "E2E key …" API keys and 43 unanswered `e2e-…@example.test`
  invitations are deleted from ITML's workspace (tenant …0101). Backups:
  `cleanup/e2e_api_keys_backup.csv`, `cleanup/e2e_invitations_backup.csv`.
- Left in ITML's workspace, not approved: 4 revoked "CI key" keys,
  8 `@example.test` invitations (4 of them accepted) and 26 members with
  `@example.test` addresses (22 of them owners).
- `buyer_concentration`, `supplier_dependency` and `contract_modification_stats`
  were rebuilt from `db/marts/analytics_marts.sql` (DROP + CREATE in one
  transaction under the mart-refresh advisory lock, 97 s). Same row counts.
  ITML's buyer dependency is now 170,378 € before VAT (was 211,268.72 € with
  VAT). 859 contracts rise 50% or more (was 24,046).
- The 25 Dec 02:30 cycle: ΚΗΜΔΗΣ 16–25 Dec failed at 04:40 Athens time with
  "rate limited, retry_after=None", after it had stored 22 Dec 2,715, 23 Dec
  1,498 and 24 Dec 711 acts. The cursor stays at 15 Dec, so the next cycle
  redoes 16 Dec onward. The cycle then ran TED and grouping, and was in the
  document/registry enrichment step at 09:50 Athens time.

## 23 December (night) — UI/UX review and the fixes that followed

The owner asked for a review of the UI/UX against ISO 9241-110, WCAG 2.2 and
similar tools, then: "correct them all", committing and pushing each fix once
it is checked. The review script (read-only, Playwright + axe) is
`scratchpad/ux/audit.cjs` in the session scratchpad, not in the repo.

1. **Company amounts before VAT; unsigned lots count.**
   - ΚΗΜΔΗΣ puts the act's total *with* VAT on the supplier (97% of supplier
     records since July 2025). Company figures used it while market figures use
     the total before VAT, so every company figure was 24% too high.
     `market_scope.own_amount_sql()` is now the one rule (records, top
     suppliers, competitors, analytics, intelligence, exports, risk
     indicators, and the `buyer_concentration` / `supplier_dependency` marts).
   - "Contracts win over awards" dropped an award for a lot nobody had signed
     when another lot of the same tender had a contract (ITML's Παλαιό Φάληρο
     award, 110,000 €). `OTHER_LOT_AWARD_SQL` keeps such an award unless its
     company holds a contract there or a contract repeats its amount (Sep–Dec
     2026: 1,883 awards / 32.7 M € come back; 116 repeating a contract's
     amount, 1.1 bn €, stay out).
   - Live: ITML 2 tenders / 280,378 € (was 1 / 211,268.72 incl. VAT); Uni
     Systems 580 / 624.2 M € (was 577 / 774.0 M €); ΟΤΕ at ΚτΠ 609.1 M €.
   - Test: `tests/integration/test_own_amounts_db.py`.
   - The two marts need DROP + CREATE live (with `contract_modification_stats`)
     in a quiet moment; until then the company page's buyer-dependency euros
     still include VAT.

2. **The tender list is the first screen** (5e97f50).
   - `/` opens on "Διαγωνισμοί για την εταιρεία σας": a sortable table
     (`components/opportunity-table.tsx`) with Αξίζει / Θέλει σκέψη / Όχι
     filters and counts, 25 rows a page, sorted by fit, deadline or value.
   - The other tabs (before a direct award, coming up, early signals,
     tracked) load only when opened. The profile moved to its own view
     (`?view=home`) without the market pulse and repeated lists.

3. **Unknown figures say so; the list's verdict is as of today.**
   - While a figure loads or is missing the pages show "—", never 0 or
     0 €; "nothing found" appears only after the request succeeded.
   - Stored verdicts are written when a tender is scored, but "little time
     to prepare" (under 5 days) depends on today. `verdict.as_of_now()`
     applies it when the list is read, so the list says what the tender page
     says (Παλλήνη: Θέλει σκέψη on both).
   - Fixed with it: the market dashboard's concentration query lacked the
     gross amount `own_amount_sql()` needs (regression from item 1), and ten
     integration tests used the local date while Postgres runs on UTC, so
     they failed between 00:00 and 02:00 Athens time.
   - Tests: `tests/unit/test_verdict_as_of_now.py`, the end of
     `tests/integration/test_verdict_db.py`.

4. **Greek only; internal fields folded away.**
   - English UI strings on 18 pages went from 447 to 152; what is left is
     data (company names, tender titles) and standard terms (CPV, TED,
     Word, Slack, webhook). Scan: `scratchpad/ux/english.cjs`.
   - `apps/web/src/lib/labels.ts` (`codeLabel`) turns API codes (act
     types, statuses, roles, sources, requirement kinds, plans) into Greek
     wherever they are shown; unknown codes show as plain words.
   - Record ids, the tender's data-quality keys (freshness,
     lifecycle_confidence…), enrichment coverage and source history sit in
     a closed "Λεπτομέρειες δεδομένων" block (`DataDetails`).
   - The tender page showed the stored amounts, which include VAT, next to
     a summary before VAT. `/v1/processes/{id}` now also returns
     `*_value_net` from the same acts; the page shows before VAT and says
     "με ΦΠΑ" only when that is all there is. The summary's amount is
     before VAT with "€".
   - The company page shows only the domain of the ΓΕΜΗ e-mail (ITML's is
     an accountant's own address). Its contract list shows amounts before
     VAT.
   - Help articles, framework notes and status names are Greek in the API.

5. **One navigation everywhere; views are URLs; phones see the list.**
   - `components/app-frame.tsx` puts the sidebar (`app-sidebar.tsx`) and
     the one `<main>` around every signed-in page; login, callback,
     pricing, status and help stand alone. Detail pages mark their section
     (tender → Ευκαιρίες, company → Ανταγωνισμός, buyer → Αναλύσεις,
     contract → Αρχείο). The layout no longer has its own `<main>`, so the
     nested-main finding of the review is gone.
   - Views live at `/?view=…`. On the home page they switch with
     `window.history.pushState` (Next keeps `useSearchParams` in step, no
     server round trip); Back walks through views and pages. Ctrl+K opens
     the archive and focuses its search.
   - Markets: a picker searches the Greek CPV names (new
     `GET /v1/markets/cpv-search?q=`, accents ignored, broader codes first)
     and regions come from a list; test `test_cpv_search_db.py`.
   - Phones (≤760 px): the menu folds behind "Μενού" with the current
     section shown, the filters fold behind "Φίλτρα", the top bar is one
     row. The first tender row now starts at 603 px (Pixel 7 and iPhone 13;
     was 970 px, below the first screen).

6. **Readable text: one type scale, enough contrast, short answers.**
   - `globals.css` had 81 font sizes, 188 of them under 12 px (down to
     8 px). Every size is now one of six variables at the top of `:root`:
     `--fs-label` 12 px (badges, eyebrows, table heads, meta lines),
     `--fs-small` 14 px (secondary text, tables, notes), then 16, 18, 22 and
     28 px. The mapping script is `scratchpad/ux6/typescale.py` (labels by
     element and class name; everything else read as text).
   - 84 grey text colours on light panels were darkened to at least 4.6:1
     on the darkest light panel (`scratchpad/ux6/contrast.py`); grey text
     on the dark sidebar and login panel was left as it was.
   - Measured on 13 pages (`scratchpad/ux6/check6.cjs`): no text under
     12 px, no paragraph or cell under 14 px, no text under 4.5:1 apart
     from a disabled button (exempt).
   - The page title takes the row; the buttons wrap under it. Titles over
     70 characters (tender titles in capitals) are 22 px: the Παλλήνη title
     is 3 lines at 794 px instead of 9 lines in a narrow column.
   - The verdict card shows each answer's first sentence with
     "περισσότερα"; the decision report shows them whole. The direct-award
     cost answer now starts with the money ("Αν την πάρετε, σας μένουν
     περίπου …").
   - Region names instead of NUTS codes: `services/geospatial/nuts_names.py`
     and `nutsName()` in `apps/web/src/lib/regions.ts` (tender summary
     "Τόπος εκτέλεσης", locations, market subtitle, buyer map, company
     office).
   - The decision report's heading showed the budget with VAT (35,712 €)
     under a page that says 28,800 € before VAT; the report now returns
     `budget_net` and shows it.
   - Also fixed: the top bar's logout button sat on its own row, and the
     scope bar's Apply button covered "Προφίλ" once the sidebar narrowed
     the page.
   - Tests: `test_tender_brief.py` (region names), `test_verdict.py`
     (money first), `test_verdict_db.py` (report `budget_net`).

7. **Long pages come in pages; the open list shows every open tender.**
   - Company contracts: `GET /v1/companies/{id}/contracts?limit=&offset=`
     returns 25 awards and contracts a page, newest first, with `total`;
     payments are left out (they repeat the contracts). Rows carry
     `event_date` and skip the per-row summary and documents
     (`build_contract_response(..., with_publication=False)`): 25 rows took
     40 s with them, 1.25 s without. Uni Systems: 1,118 records, page
     5,872 px tall (was 226,898).
   - Buyer staff: `GET /v1/buyers/{id}/decision-makers?limit=&offset=`, 12
     a page, followed people first, with `total`. The largest buyer has
     4,861 people; the call took over 2 minutes (one query per person) and
     now 0.26 s. Its note is Greek now.
   - In the browser, `components/paged-list.tsx` pages lists the API
     already sends whole (buyer suppliers, notices, renewals; company
     active contracts, partners, funded projects), 10 a page with `Pager`.
   - The open-tender list no longer sends the period: it kept only tenders
     published inside it, so with the current month ITML's list lacked 27
     worth-bidding tenders published in November (119 GO shown, 146 open).
   - The default period is the last 30 days, not the calendar month (empty
     on the 1st). Saved calendar months move to it once (scope version 3);
     a saved default keeps rolling (`rollingPeriod`); a chosen period stays.
   - Twelve months was the plan but was measured first (24 Dec, during the
     nightly run): regions, region activity and competitor discovery hit
     the 300 s limit for 12 months (1 month: 269 s, 44 s, 166 s); locations
     3 s → 107 s, top suppliers 9 s → 44 s. None of these filters has a date
     index and each computes the date in its own column order. A rewrite
     starting from the CPV index was tried: regions 379 s → 87 s, but the
     market overview got slower (133 s → 300 s+) with 128 MB shared_buffers
     and full swap, so it was reverted. Needed before 12 months: the
     approved shared_buffers restart, one event-date expression and its
     index, then measure again.
   - Still slow: the company summary for very large suppliers (Uni
     Systems 68 s under load; ITML 0.08 s), so their page waits.
   - Alerts, exports and the relationship explorer show the period as
     "25/11/2026 – 24/12/2026" (`periodLabel` in `lib/format.ts`).
   - Tests: `test_company_contracts_page_db.py`,
     `test_buyer_staff_page_db.py`; `core-flows.spec.ts` now expects the
     open list without a period.

8. **The buyer page answers "is this buyer worth it?" first.**
   - Order: Αξίζει ο φορέας; (payment record) → Ποιος κερδίζει (largest
     suppliers) beside Τι αγοράζει (CPV groups, now with their Greek names
     from `cpv_codes`) → spend per year and process times → contract ends
     and recent notices → map → registry facts and funded projects.
   - The named staff ("Στελέχη του φορέα", Διαύγεια officials with follow
     bells) sit in a closed section at the bottom and load only when it is
     opened. Nothing was removed.
   - The record id moved into "Λεπτομέρειες δεδομένων".
   - Sections fed by the buyer analysis show "Υπολογισμός" while it loads;
     before, they stood empty and the map said there were no points.
   - Test: `test_top_suppliers_db.py` (CPV group names).

9. **Keyboard and screen readers.**
   - axe (WCAG 2.2 AA rules, `scratchpad/ux6/axe9.cjs`) on 12 pages found
     one fault left after items 1–8: tables built from `div role="row"` held
     links, selects and badges directly, so screen readers could not read
     them as cells. The members table (settings), the tracked tenders, the
     relationship table and the two source tables (Αναλύσεις → Πηγές) now
     have `role="cell"` and `role="columnheader"`. Their English headings
     (Evidence, Resource, Window, Dataset, Adapter, Schema, Status,
     Confidence, Graph/Table) are Greek. The scrolling relationship table
     can be reached with Tab.
   - On a phone the wide tables (tender suppliers, market leaders, buyers
     and regions, lot prices, head-to-head, tables read from documents)
     scroll sideways, and the keyboard could not reach them.
     `components/scroll-table.tsx` makes such a table a named region with
     a Tab stop only while it is wider than its box.
   - Focus rings were 14–22% opaque blue, hard to see on the light panels
     (found by a Tab walk, `scratchpad/ux6/keys9.cjs`). They are now one
     2 px ring `--focus-ring: #1f5c99` (6:1 or more on every light surface),
     plus a rule for anything focusable without its own. Date fields also
     show it on their calendar button.
   - Checked: the first Tab is "Μετάβαση στο περιεχόμενο" and Enter moves
     into the page; every Tab stop on home, tender, company, buyer and
     settings shows a ring; axe finds no violations on desktop or phone
     width.
   - `core-flows.spec.ts` uses the Greek names now (Παρακολούθηση,
     Βεβαιότητα, Πίνακας). The e2e suite was not run: it changes the live
     workspace.

**Tests after all nine (24 Dec):**
- Unit and contract: 1061 passed.
- Integration on a new empty `procintel_full_test_1224a`: 146 passed, 5 skipped.
  - It was built by migrations, then `db/marts`, then `db/seeds`. Without the
    seed, `test_what_changed_db` shows the code IN_LIQUIDATION instead of the
    Greek name.
  - The reused `_1223h` gave 12 failures, all from rows earlier runs left
    behind (duplicate keys, extra alert events, documents already stored).
    Integration tests need a new database each full run.

**Found during the review, not touched (needs the owner's approval):**
- The live DB has 18 "Test Tenant" tenants from July 2026, each with an active
  alert rule "test rule"; 12 of them have no filter.
  - They hold 721k of the 769k `alert_events` (472 MB).
  - Each nightly cycle adds about 63k more, row by row.
  - Turning the rules off (`is_active = false`) is reversible.
- ITML's settings list about 45 "E2E key …" API keys and e2e-…@example.test
  invitations from e2e runs. The workspace is called "Procintel Local
  Workspace".
- Still open from the review:
  - A 0-award accounting firm ranks first among ITML's competitors.
  - The tender page asks for /v1/bids/{id} and gets 404.
  - Quantities show as "480.000000".
  - The company summary for very large suppliers is slow.

## 23 December (evening) — pages count like the chat; price check and company comparison

What changed (committed and pushed as d6dd9e1 and a0b07a9):

- **One count for pages and chat.** `services/analytics/records.py` holds
  `market_summary`, `cpv_mix` and `company_record`. They give one count per tender,
  contracts over awards, the latest amendment, the company's own share, and no
  payments.
  - The buyer page, buyer suppliers, buyer intelligence, company page, supplier
    intelligence, competitor profile and the competitor list now use them.
  - Live, with ITML's tenant:
    - ΚτΠ: 344 tenders, 1.79 bn € (was 16.4 bn €).
    - Uni Systems: 577 tenders, 774.0 M €, 277 buyers, the same on every page and
      in the chat.
    - Uni Systems at ΚτΠ: 23 tenders, 283 M €.
  - The labels say "διαγωνισμοί".
  - Not changed: the `supplier_dependency` mart (buyer dependency on the company
    page) and the buyer page's map values still sum records. The competitor
    list's exposure and buyer counts still include payment acts.
- **One company's tenders start from its own acts.** `Scope.supplier_id` builds a
  `supplier_acts` CTE in `taxonomy_ctes`, and the subject's CPV and title matches
  are looked for only among those acts. Same counts; with a subject, Uni Systems
  went from 5.7 s to 1.1 s.
- **Chat tool `price_check`** (`services/analytics/price_check.py`). It uses the
  bid report's comparison group (signal P-01).
  - Past winners' discounts (25%, median, 75%), turned into euros for this
    tender's budget, plus the size of similar contracts.
  - The buyer's own record when it has at least 3 priced tenders.
  - The 10 past tenders closest in size, newest first.
  - Awards that only repeat the budget are not prices.
- **Chat tool `compare_companies`** (2–4 companies by name, ΑΦΜ or «εμείς»).
  - For each company: tenders, money, buyers, money per tender and main CPV codes.
  - The buyers they share, and head-to-head records. Head-to-head covers only
    award decisions that list every bidder, which is partial coverage, and for
    the big firms it is usually 0.
  - With no subject it covers all their work, not our field
    (`resolve_scope(profile_default=False)`).
  - Sole traders are refused without repeating the name.
- **Finding a tender by its buyer.** When the title words find nothing, words
  that name few buyers (≤ 100 names, e.g. «Περιστερίου», not «Δήμου») choose the
  buyers. Every word must then be in the tender's title or the buyer's name.
- **Tests and validation:**
  - `tests/unit/test_price_check.py`.
  - The comparison in `test_top_suppliers_db.py`, the price tool in
    `test_price_check_db.py` and the buyer-word search in
    `test_assistant_tools_db.py`.
  - `test_price_check_db.py` failed alone on a fresh database (5 priced tenders,
    not 7), both before and after these changes: the stored calibration
    limited the window to 4 months. The test now pins `usable_months`.
  - Suites: unit + contract 1056 passed. Integration on fresh
    `procintel_full_test_1223h`: 142 passed, 5 skipped. Web: tsc and eslint
    clean.
  - Eval: 7 new questions (`price-*`, `comp-*`); all pass on live data
    (4–9 s each).
- Deployed: api (twice) and web, 23 Dec 14:20–14:40 UTC. Not rebuilt:
  job-worker, platform-maintenance and ingestion-scheduler (none serves these
  answers; the job-worker was mid-job).
- **Postgres `shared_buffers` = 2 GB** (approved). `ALTER SYSTEM` is written to
  `postgresql.auto.conf` and takes effect at the next Postgres restart. The
  restart is waiting because the 22 Dec cycle is still fetching ΚΗΜΔΗΣ payments
  (400–600 an hour, cursor at 15 Dec). A restart now would fail the cycle without
  advancing the cursor, and tomorrow's cycle would fetch those 7 days again.
  Restart in the gap after the cycle logs "next daily ingestion" and before
  02:30, then check `SHOW shared_buffers` and re-time the competitor list.

## 23 December — state of the background jobs (afternoon)

- `procintel-catchup-1221` finished at 14:14 Athens time (exit 0; its last step
  was the web-intel financials).
- Before that, `procintel-catchup-1221` (`run-once`, started 21 Dec 08:28) had
  finished the marts and pre-tender signals and was crawling
  company websites at 15:00. Two marts failed in it: `cycle_time_metrics`
  ("could not resize shared memory segment … No space left on device", while
  the scheduler's 22 Dec cycle ran at the same time) and `renewal_signals`
  (skipped because it depends on the first). Both keep their previous
  contents. `/dev/shm` in the Postgres container is 256 MB, 2% used when
  checked.
- The scheduler's cycle that started 22 Dec 02:30 has not logged its end
  yet; it was evaluating alert rules.
- So the approved `contract_modification_stats` DROP + CREATE is still
  waiting for a quiet moment.

## 23 December — competitor page ("Ανάλυση ανταγωνιστικού market") hung

- Cause: `/v1/competitors/discover` read all two million supplier entries
  before keeping the profile's market and period. On ITML's profile
  (CPV 72+48) it ran past the API's 300 s statement timeout. The page then
  retried once, so it showed the loading state for about ten minutes.
- `apps/api/routers/competitors.py`, same answers:
  - `eligible_award_facts` keeps only the processes in the CPV or keyword
    scope (`taxonomy_processes`) and the dates, before any later step.
  - `scoped_processes` checks `p.id IN (SELECT …)`, not `EXISTS`. Inside an
    OR, Postgres ran the EXISTS once per process against the whole CTE: 33,671
    processes × 20,000 rows, 80 s of a 114 s history query.
  - The reference company's buyers, and the head-to-head count in a
    competitor's profile, are two indexed lookups each (10–12 s → under 0.5 s).
- Checked against the old code on live data; every result was identical:
  - `cpv 7226`, whole history: new 13.8 s, old 654.6 s.
  - Eight more scopes, compared with the old code plus only the IN change
    (CPV 7226 for a year, over 50k and in Attica; 4846+7241; ITML's 72+48 for
    a year and for the whole history; a keyword alone; CPV AND keyword). The
    new code was 1.3–11.7× faster.
- Live API after the deploy on 23 Dec, ITML's profile:
  - current month: 29.7 s on the first call, 6.5 s after;
  - a year: 44.0 s cold, 8.4 s warm;
  - whole history: 19.4 s;
  - one competitor's profile: 6.8 s.
  - Before the fix, the current month timed out at 300 s.
- `tests/integration/test_competitor_reference_db.py`: period and history
  counts, shared buyers and the head-to-head count. It passes on the old and
  the new code.
- Still slow: "Συνολική βάση" (no filters) reads every award, 66 s on the
  live API; it was built the same way before. Postgres runs with the default
  128 MB `shared_buffers`, so cold runs read gigabytes from disk.

## 23 December — the analytics chat is now a tool-using analyst

Replaces the keyword router (and the 23 December "top suppliers" answer below)
in `POST /v1/intelligence/assistant`. Asked by the owner: "make the assistant
super duper". Not committed yet.

- How it works (`services/assistant/agent.py`): the model (Responses API,
  function calling, `llm.respond`) gets the workspace (company, ΑΦΜ, profile CPV
  and words, today, the page's period and the region list), the last 8 chat
  messages and 13 tools; it calls tools, reads their results, and writes the
  answer. At most 5 rounds and 8 tool calls; after either it must answer with
  what it has and say what it did not check (one question fanned out to 15
  calls). Each tool runs in its own savepoint with a 120 s statement timeout; a
  failed tool is told to the model, which says that part is unavailable. A model
  turn may take 90 s (the API's shared HTTP client stops at 10 s); a failed turn
  gives the "no model" reply rather than an error.
- Follow-ups: each answer carries `memory`, the rows it showed with their ids
  ("[Στοιχεία της απάντησης: «…»: 1) ΑΛΦΑ ΑΕ (id …); …]"). The web sends it back
  with the answer's text, so "και ο δεύτερος;" names an exact company or
  tender.
- Names (`find_entities`, `_one` in `assistant_tools.py`): a near-exact name
  wins; otherwise, among names equally close, the busiest wins when it has at
  least 20 tenders and 5 times any other ("Uni Systems" has a 7-record
  duplicate beside the real 2,151); else the user is asked which one.
- Number check (`services/assistant/numbers.py`): every number in the answer
  must be in a tool result or the conversation (rounding like "32,4 εκ. €" and
  ratios as % allowed; ΑΦΜ/CPV exact; dates, years, list markers and counts up
  to 10 pass). Otherwise one rewrite is asked for; what is still unsupported
  is returned in `unverified_numbers` and shown under the answer.
- Tools (`apps/api/assistant_tools.py`), all over the app's own calculations:
  top_suppliers, top_buyers, market_summary (per year: tenders, value,
  buyers, winners, 25%/median/75% tender value, share of the top 1 and 5),
  regions (also moves the map), contract_changes, open_tenders (with the
  workspace's verdicts, in the badge's Greek words, and the total),
  tender_report (the bid report), buyer_profile (field per year, payment
  record, usual suppliers), company_profile (own company when none named;
  head-to-head and rivals), my_competitors, coming_up (yearly pattern, never
  end dates), direct_award_watch, measured_accuracy. Sole traders and people
  are hidden before the model sees anything; ambiguous names come back as a
  question to the user.
- Subjects (`services/assistant/context.py`, `topic_scope`): the model gives
  the user's wording plus one or two CPV-catalogue wordings ("καθαριότητα
  σχολείων | καθαρισμός σχολείων"). CPV descriptions are matched without their
  "εκτός από …" part: 30000000 and 51000000 say "except software", and made
  "λογισμικό" all office machines and installations. A matched code whose
  sub-codes also match keeps its whole branch; a matched broad code whose
  sub-codes do not (90911000 cleaning of buildings, under 909 cleaning and
  sanitation) counts only as itself. The codes are then merged into the
  broadest wholly matched prefixes (λογισμικό: 310 → 105), and the query first
  keeps the matched divisions (19.4 s → 1.2 s). An extra wording needs at
  least two words ("καθαρισμός" alone brought in water treatment). A subject
  of only short words is sent back to the user. No subject = the profile's
  field. Fixed on the way: `rstrip("0")` turned 90000000 into "9%", all of
  divisions 90–99.
- Shared counting (`services/analytics/market_scope.py`): contracts and awards,
  one per tender, dates `COALESCE(decision, publication, submission)`. New: an
  amendment is published as another contract carrying the new total (AMENDS
  link), so market answers keep only the latest version: 25,575 of 463,147
  live contracts were replaced by a later one, and one 32 M contract counted
  as 222 M. The changes answer keeps the first version instead. Amounts over
  2 bn € count the tender but not its value: 24 contracts and awards are over
  1 bn, typing slips such as an ΑΔΑΜ typed as 702,410,103,004 € for toner,
  and they put sole traders at the top of value rankings.
- Market summary fix (`queries.market_summary`): it joined each tender to its
  winners before adding up, so a tender's value and its place in the
  25%/median/75% figures counted once per winner. The top-5 share counted a
  tender shared by two of them twice (it could pass 100%); it is now the
  share of tenders won by at least one of the five. ΠΕΡΙΦΕΡΕΙΑ ΑΤΤΙΚΗΣ showed
  10.9 bn € instead of 1.12 bn € (a school-transport contract has 187
  winners). Tender counts were right. Tenders without a date no longer stand
  in for the overall row.
- Company and buyer profiles no longer pass on the pages' sums. The company
  page adds the company's amount on every record (payment orders included),
  and the competitor profile adds every record of a tender. For Uni Systems
  at ΚτΠ it said 43 tenders and 1.31 bn €; counted like the rankings it is 23
  and 283 M €. The buyer page adds every contract's gross amount, each
  amendment included: ΚτΠ 16.4 bn € there, 1.79 bn € counted once per
  tender. The tools now use `queries.company_buyers` (a supplier filter on
  the shared scope) and `market_summary` for the buyer; field and region
  breakdowns keep their counts without values. The pages themselves are
  unchanged.
- Response: `answer`, `tables` (title, columns with kinds, rows, link template
  such as `/companies/{entity_id}`), `suggestions`, `tools` (name, arguments,
  ok, seconds), `unverified_numbers`; `data`/`visualization` still feed the
  map. Request: `history` (role user/assistant, text).
- Web (`apps/web/src/app/page.tsx`, `components/copilot-table.tsx`): sends
  the conversation; shows each answer's tables with links to the company,
  buyer and tender pages, CSV download (";" and decimal comma for Greek
  spreadsheets), "all rows", follow-up buttons, and a warning line for
  unverified numbers.
- Measured live (nightly cycle running, cold cache): most answers 4–16 s;
  buyer profile ~45 s; the whole-history field questions for regions and
  competitors took 50–100 s (the region placement was rewritten per tender:
  45 → 23 s warm).
- Question set: `tests/assistant_eval/questions.json` (100 items, 113 turns,
  with follow-ups, typos, Greeklish, privacy and out-of-scope questions);
  `scripts/assistant_eval.py` scores routing, arguments, tool failures and the
  number check. Run on the live data with the page set to December 2026:
  - Run 1 (before the counting and subject fixes): 105/113 turns.
  - Run 2 (23 Dec afternoon, with integration tests, image builds and the
    catch-up job on the same database): 105/113 again. Every answer's
    numbers were found in the tool results (113/113), arguments 113/113,
    routing 111/113. Seven failures were 120 s timeouts: my_competitors ×4,
    and one each for top_suppliers over the whole history, contract_changes
    and direct_award_watch. The eighth was a vague name the model asked about
    instead of looking it up; that is now an instruction.
  - Re-run of those 8 turns on a quieter database: 6 passed; the two left
    were my_competitors timeouts.
- Timing varies with disk reads, not with the question: the same competitor
  search (ITML's field, December 2026) took 25, 46, 61, 86 and 124 s and
  sometimes over 150 s, on fresh or reused connections, with custom or
  cached plans. Postgres has the default 128 MB `shared_buffers`; raising it
  needs the owner's approval. The market summary now reads the scope once
  (two statements before): 131 s → 12.7 s for one question on the live app.
- Tests: `tests/unit/test_assistant.py` (number check, tool loop with a
  scripted model, strict schemas), `tests/integration/test_top_suppliers_db.py`
  (counting, amendments, buyers, market, entity matching, the endpoint end to
  end with a scripted model and a follow-up), and
  `tests/integration/test_assistant_tools_db.py` (open tenders, ΑΔΑΜ/title
  search, regions and the map, region names, refused subjects).
- Live data issues found: the NUTS table writes "Aττική" and "Aνατολική
  Μακεδονία" with a Latin A (handled when loading regions); the competitor,
  company and buyer pages' "αξία" sum every record of a tender, payment
  orders and each amendment included (not changed); contract_changes reads the live
  contract_modification_stats, still the old definition until the approved
  DROP + CREATE runs after the cycle, so its increases are overstated until then.
- No funding (ΕΣΠΑ) tool: the funding data holds 2,466 mostly finished
  projects with people's names. The assistant says it cannot answer.

## 23 December — analytics chat: "ποιοι ΑΦΜ πήραν τις περισσότερες συμβάσεις"

Superseded the same day by the tool-using analyst above: `read_question`,
`listing` and `_top_suppliers_answer` are gone; `top_suppliers` and
`topic_scope` remain as its tools' calculations.

- It answered "the sample is empty" every time a period was set (the page
  always sets one). It filtered on `decision_date`, which is filled on 1 of
  about 2 million supplier records. It also counted payment orders as
  contracts, ranked by value whatever was asked, ignored the subject in the
  question, and inflated sums through two joins.
- `services/analytics/top_suppliers.py`, called from
  `_top_suppliers_answer` in `apps/api/routers/intelligence.py`:
  - The model (`read_question`, structured output) reads the subject and any
    period stated in the question. Without a model, the profile's field and the
    page's dates apply.
  - Subject → CPV codes whose Greek description has its words in order and
    close together (72261000 for "υποστήριξη λογισμικού", not 72000000), or
    titles with all its words (one LIKE per word for the trigram index).
  - Contracts and awards only, one per tender at its larger amount; dates are
    `COALESCE(decision, publication, submission)`; ranked by count unless the
    question asks about money.
  - ΑΦΜ only when it has 9 digits (merged records carry two run together).
    Sole traders are counted but shown as "Ατομική επιχείρηση" without name or
    ΑΦΜ (spec §41.2).
  - The exact list comes first; the model only adds remarks after it, in plain
    text (the chat showed `**` as typed). The chat keeps line breaks
    (`white-space: pre-line` in `globals.css`).
- Live: 2.5 s warm; the first question of a period read cold took 136 s while
  the nightly download was running.
- Tests: `tests/unit/test_top_suppliers.py`,
  `tests/integration/test_top_suppliers_db.py`.
- Not changed: the chat's other answers (amendments, payments, renewals,
  funding, concentration) ignore the profile and the dates, and "renewals"
  presents contract end dates as the next tender, which the owner ruled out.

## 22 December — "βύσμα" relationship traces, measured

- Question from the owner: do signs of a cosy buyer–supplier relationship
  predict that the buyer's known supplier wins, better than the two Skip rules
  (`SAME_WINNER`, `CLOSED_TO_NEWCOMERS`)?
- `services/analytics/relationship_traces.py` computes, for one buyer, one
  company and one field (CPV, 4 digits), from records published before a
  date: how much of the company's work comes from the buyer and how much of the
  buyer's field goes to it; its share of the field done for this buyer and how
  many buyers it has in the field; the buyer's single-offer tenders; its direct
  awards to the company and runs of small direct awards adding up above 30,000 €;
  contracts amended to a higher total; cancelled tenders, and cancelled ones
  the company won afterwards. Trace 7 (bidders sharing address, phone or
  e-mail domain) is not computed: losing bidders are known for about 1,100
  award decisions only. Worded as a pattern, never about people or intent.
- `services/analytics/backtests/relationship_traces.py` measures them on the
  odds backtest's sample (`backtests/odds.py` now exposes `evaluate()` and
  `chosen()`): check-half AUC alone, with the odds score (logistic regression,
  pure Python: no numpy in the image), and as a Skip rule under 8%. Resumable:
  `python -m services.analytics.backtests.relationship_traces --since 2026-07-01
  --until 2026-12-15 --limit 2500 --records X.jsonl --report Y.json`.
- Result on 5,000 awards (Jul–Dec 2026; check half 1,230 tenders and 1,261
  direct awards): odds score AUC 0.788 / 0.755. "The buyer has awarded this
  kind of work before" (W-01 exists) lifts it to 0.815 / 0.775. On top of that
  every trace moves it by −0.006 to +0.004, which is noise, and none finds a
  group under the Skip line that the rules miss. Newcomers won 52–57% where
  the buyer awarded such work for the first time, 13–18% otherwise; 32 Skips
  (both halves, tenders) were first purchases and newcomers won 15 of them.
- So the traces stay out of the verdict. At most two may be shown as plain
  facts about the likely winner (share of its work from this buyer; share of
  its field work done for this buyer).
- Found on the way: `contract_modification_stats` (db/marts/analytics_marts.sql)
  adds each amendment's amount as an increase, but amendments state the new
  total: 24,046 contracts look up 50% or more, about 635 are.

### First purchases in the odds (approved 22 December)

- `BidSignals.first_purchase` (`is_first_purchase`): the buyer is known and has
  awarded nothing with the same first four CPV digits in the period (no W-01).
- The odds calibration gets `first_purchase_bands` and `bought_before_bands`
  when the fit half has 60 or more first purchases; `estimate(first_purchase=)`
  reads them. `bands` still covers all tenders, so code from before (the
  scheduler until its restart) behaves as it did.
- Verdict: a LOCKED tender that is a first purchase is Consider
  (`FIRST_PURCHASE`, low certainty), never Skip. With the new bands it rarely
  happens: first purchases come out at 43-66% (tenders), 51% (direct awards).
- Calibrated by hand twice on 22 Dec (2026-07-01..12-15, 2,500 per kind; the
  second pass only refreshes the verdict figures under the new bands). Tenders:
  Go 42.8% of 754 (was 34.5% of 1,123), Consider 19.3% of 539, Skip 2.9% of
  1,207 (was 4.0% of 1,239). Direct awards: Go 35.1% of 1,518, Skip 2.5% of 597.
  The earlier calibration rows stay in `analytics_calibrations`.
- Deployed to api, job-worker and platform-maintenance at 08:40; all 12
  profiles queued `VERDICT_RULES_CHANGED` at 10:15. The scheduler was in the
  02:30 cycle (ΚΗΜΔΗΣ at about 750 records an hour) and is restarted on the new
  image only when that cycle ends.

### contract_modification_stats corrected (approved 22 December)

- The current value is the total of the latest amendment along the AMENDS
  chain (9,837 of 36,542 links amend an amendment), never a sum; totals more
  than ten times off the original are ignored. Same rows and amendment count
  as before. On live data: 857 contracts up 50% or more (was 24,046), 3,753 up
  at all, 2,567 down. Test: `tests/integration/test_contract_modification_stats_db.py`.
- Live: not applied yet when committed. It is applied with DROP + CREATE once
  the 22 December 02:30 cycle ends (it builds in about 2 minutes); the nightly
  marts refresh keeps it current from then on.

## 21 December — the nightly cycle stuck in TED matching, and the slow pages

- The 02:30 cycle on 21 Dec: ΚΗΜΔΗΣ stopped after 56 min on "rate limited"
  (375 records saved). TED then ran from 03:26 Athens at about 2 minutes per
  notice, so scoring, the measurements and web intel never ran.
- Cause: `services/ingestion/connectors/ted/resolve.py` `_buyer_match_clause`
  combined the process's buyer column with an EXISTS over the act parties
  using OR, so Postgres could use neither index and scanned all of
  procurement_acts (3.3 M rows, 6.5 GB) for each notice.
- Fixed and pushed (a3d3bfa): one IN over two indexed lookups. On live data it
  takes 0.07 s per notice; 11 of the 12 existing TED links come back the same
  (the twelfth notice was later moved into its own process). Test:
  `tests/integration/test_ted_buyer_match_db.py`. The scheduler was rebuilt and
  restarted at 10:25 Athens; that stopped the stuck TED step, and its
  connector_runs row stays RUNNING.
- ITML was rescored at 10:26 Athens. The scores from 20 Dec 23:01 still used
  the noisy keywords from the e2e incident, because the keyword fix at 00:20
  was a direct SQL update. The same steps as a profile save:
  - classification_version bumped from 300 to 301;
  - the 8 noisy KEYWORD terms in business_profile_terms set inactive (the
    home page builds its keyword suggestions from active terms);
  - a rescoring job queued; it finished at 10:51 with 1,246 scored tenders
    (2,302 with the noisy keywords).
- ANALYZE on the whole database, then VACUUM (ANALYZE) on the 15 main tables:
  7 minutes. Crash recovery had reset the table counters, so autovacuum would
  not have started on its own. The opportunities list went from 70–135 s to
  2.8 s.
- Coming-up was the remaining slow page: 447 s, past the API's 300 s timeout.
  For each of the 1,873 candidate contracts it read the buyer's whole history
  again (6.6 M act lookups). Rewritten (`services/analytics/coming_up.py`,
  uncommitted) to read the later contracts and notices once and join them to
  the candidates: 26.8 s, against 352 s for the old query in the same
  conditions. On live data it gives the same contracts and the same "signed
  again" flags. 10 contracts name another announced tender, each a tie on
  publication date: the old query picked one at random, the new one picks by
  process id.
- The direct-award watch takes about 15 s warm (its two history queries take
  7.3 s and 6.3 s), and its plans are sensible; left as is.
- Started from the new image, with ΚΗΜΔΗΣ at 60 requests a minute because it
  refused us overnight:
  - the ΚΗΜΔΗΣ catch-up `procintel-catchup-1221` (`run-once`; it then runs
    TED, the marts, scoring and web intel);
  - the history retry pass `procintel-load-a-1221` (scripts/load_khmdhs_ranges.sh
    with the same steps, resuming). One day, 2026-06-09 requests, keeps timing
    out on the ΚΗΜΔΗΣ side and is retried in later rounds.
  The old containers procintel-load-a and procintel-catchup-1220 are left
  stopped.
- Dropped the 35 test databases (about 850 MB). Freed 5.5 GB of Docker build
  cache older than two days. Not touched:
  - the old databases (slices, the 1 Dec candidate, `procintel`,
    restore_check; about 10 GB);
  - 72 stopped containers (about 24 GB of writable layers);
  - unused images (about 54 GB).
  C: gains nothing until Docker's disk file is compacted. That needs Docker
  Desktop closed and `wsl --shutdown`, so it has to be done from Windows.
- Only 12 of 15,156 TED notices are linked to a ΚΗΜΔΗΣ process: an older
  matching weakness, not looked at yet.
- Evening of 21 Dec, the catch-up and the history pass:
  - The catch-up's TED step for Greece, 13–21 Dec, took 2 minutes with the
    fix. The EU benchmark countries ran too, and grouping by references
    linked 99,289 acts.
  - ΚΗΜΔΗΣ 16–21 Dec failed again on "rate limited", after 1 h 40 min at
    60 requests a minute. Its records came in, but the partition is not
    marked done.
  - The catch-up then spent hours in the enrichment queue: 10,000 document
    downloads, and 4,000 ΓΕΜΗ lookups at 8 a minute, so over 8 hours. This
    is its normal budget, not a hang.
  - The history pass `procintel-load-a-1221` finished at 11:47 Athens. One
    day is still missing: requests for 2026-06-09, which ΚΗΜΔΗΣ keeps
    refusing.
- Stopped containers: removed the 47 that held no data files. Kept 13 that
  hold files the live database points to; they must not be removed until
  their files are copied out:
  - `procintel-khmdhs-doc-drain-v1` and `-v2` hold the original PDFs of
    39,016 of the 47,542 documents (19,262 and 19,621 files, about 18.4 GB).
    These rows have `documents.object_uri = 'data/documents/<xx>/<sha>.pdf'`,
    a relative path. It resolves under `/app` inside a container, and no
    running container has those files, so the originals cannot be opened in
    the app. Their text is in `document_pages` for all 39,016, so search
    and the reader work. The fix: copy the files into the documents volume
    with the same `<xx>/<sha>.pdf` layout, then set object_uri to
    `/var/lib/procintel/documents/...`.
  - Raw payloads under `/app/raw` (adamChain, ΑΝΑΠΤΥΞΗ 2007–13 and 2014–20,
    Διαύγεια, ΓΕΜΗ) are in `procintel-khmdhs-adamchain-drain-v1`/`-v2`,
    `procintel-v7-khmdhs-drain-v3`…`-v6`, `procintel-anaptyxi-2007-drain-v1`,
    `procintel-anaptyxi-2014-drain-v1`, `procintel-diavgeia-drain-v1` and
    `procintel-candidate-gemi-drain-v3`/`-v4`. source_records has about
    121k relative `raw/...` payload_uri rows. The ΚΗΜΔΗΣ notice ones checked
    are in the raw volume; the drain ones may exist only in these containers.
  - `docker-keycloak-workspace-bootstrap-1` is a compose service and is kept.
- Unused images: not removed. Most belong to other projects (consentis,
  hivemind-poc, proposal-evaluator, r3-mydas, playwright) or are base images
  (python, node), and pulling images currently fails here (the Docker
  credential helper errors).

## 20 December — bid economics, mistyped ΑΦΜ, the remaining verdict questions

Migrations 73–76 are applied live and recorded in `schema_migrations`. All of
this is deployed. It is uncommitted on branch `bid-intelligence-dec-2026`.

- **Measured figures are renewed by the nightly cycle (evening of 20 Dec):**
  see `docs/architecture/measured-figures.md`.
  - The five measured sets (odds, coming up, direct award, repeat purchase,
    country payment record) are measured again weekly (odds monthly) on
    periods computed from the loaded data, stored in `analytics_calibrations`
    (migration 76) and read by every process within 10 minutes.
  - The shipped JSON files are only the first-start defaults.
  - The help page (`/help#figures`) shows each set's period, date, next
    measurement and main numbers, plus how the verdict did on the odds sample.
  - By hand: `python -m services.analytics.recalibrate --force [--only NAME]`.
  - The nightly web step now also reads the own company's filed statements
    (`financials --refresh-when-due`).
  - First live run, 20 Dec 21:45–23:22 Athens (`--force`): all five stored;
    96 minutes, of which the odds took 70. Next due 27 Dec (odds 17 Jan).
  - The browser suite rewrote the ITML profile's keywords (its restore step
    saved with classification on). Keywords put back to empty by hand at
    00:20 on 21 Dec; the restore now saves with `classify: false`. Scores
    and stored verdicts are recomputed by the 02:30 run.
  - The database has been slow since the 20 Dec crash: the opportunities list
    takes about 70 s and the first coming-up list about 225 s (the browser
    tests allow 30 s). Planner statistics are present, but the crash reset the
    activity counters autovacuum relies on; `shared_buffers` is the 128 MB
    default. Not yet investigated with query plans.

- **Mistyped ΑΦΜ (merges authorized by the owner for this list only):**
  `scripts/fix_mistyped_afm.py`.
  - Merged 4,558 records (4,318 typing errors and 240 with the same registered
    name). Every moved row is logged in `entity_merge_moves` (migration 73).
    The typo ΑΦΜ is kept as `AFM_ALIAS`.
  - Plan file: `~/procintel-reviews/mistyped-afm-merge-plan-2026-12-20.csv`.
  - `--undo-all` reverts everything. After the loaders finish, run
    `--sweep` to move rows they added to merged records since then.
  - 7,979 active records still carry a checksum-failing ΑΦΜ with no safe
    match. They are left alone on purpose.
- **Bid cost and margin per tender:** `services/product/bid_cost.py`.
  - The cost is estimated from the procedure, budget, pages, terms and
    guarantee. A request not yet announced, at an amount where a direct award
    is the clear rule, is costed as a direct award.
  - The margin comes from the company's filed accounts (`company_financials`,
    migration 74, read by `python -m services.web_intel.cli financials`).
    ITML: 18% from 2025.
  - The profile can override both (`bid_cost`, `margin_pct`, `bid_day_rate`).
- **Price check:** awards that only repeat the budget (49% of competitive
  awards) are left out. Unit prices come from contract line items
  (`services/analytics/unit_prices.py`).
- **"Can I bid?":**
  - Documents up to 1,500 pages are read (OCR up to 200 pages).
  - The reader flags terms reserved to one company (`reserved_to`).
  - ΕΣΗΔΗΣ full notices are not collected: its terms forbid unauthorised
    automated collection, it has no robots.txt and it sits behind bot
    protection. The ΚΗΜΔΗΣ open-data API (CC BY 4.0) stays the source.
- **Does the buyer pay / do contracts finish, and "Τι άλλαξε;":** see
  `docs/architecture/payments-and-changes.md`.
  - Payments are given as ranges because 95% of unlinked payments name no
    contract.
  - Each buyer's record is kept per day in `buyer_payment_records`
    (migration 75).
  - The country figures are measured again every week by the nightly cycle.
- **Still to do when the loaders finish:**
  1. Run the references linker.
  2. Switch the scoring trigger back on.
  3. Run `enrich_existing` and `finalize_data_plane`.
  4. Run `python -m services.analytics.recalibrate --force`, so the measured
     sets use the completed history at once instead of at their next due date.
  5. Run `fix_mistyped_afm.py --sweep`.

## Live database upgrade in progress — 16 December

The product owner chose to upgrade `procintel_candidate_20260807` in place
instead of switching databases.

- Backup: `~/procintel-backups/procintel_candidate_20260807-20261216T120434Z.dump`,
  checksum verified; a test restore matched every table, index and constraint.
- Migrations 63-65 applied, marts rebuilt, api/web/job-worker/maintenance
  redeployed with the code on branch `bid-intelligence-dec-2026`. Old container
  file systems: `~/procintel-backups/containers-20261216/`.
- Migration 69 (index on act type and date) was built on the live database
  with `CREATE INDEX CONCURRENTLY` on 18 December, 7 s, and recorded in
  `schema_migrations`; the file itself uses plain `CREATE INDEX IF NOT EXISTS`.
  It serves the "coming up" list (`docs/architecture/coming-up.md`).
- A sudden Windows restart on 18 December, 22:52, stopped everything. The
  database recovered on its own; start Docker Desktop, then postgres,
  opensearch and keycloak, then restart api, job-worker, platform-maintenance
  and web, then the loaders and `procintel-relink`.
- **Trigger switched off for the bulk load; must be switched on again:**
  `ALTER TABLE procurement_acts ENABLE TRIGGER trg_procurement_act_score_queue;`
  It queues a re-score of every workspace per inserted act, which serialises
  parallel crawlers. Re-score all workspaces once after the load.
- Loading, alerts off, restarted 17 December with the steps in the order the
  "can I win?" verdict needs them. Containers `procintel-load-a/b/c` run
  `scripts/load_khmdhs_ranges.sh`:
  1. awards, contracts and notices of 11 August - 15 December;
  2. awards and contracts of 1 July 2025 - 10 August 2026;
  3. requests and payments of 11 August - 15 December;
  4. everything else of the older range.
  Refused days are retried; progress is in `connector_runs` (resume keys
  `catchup-<from>-<to>`, `history-<from>-<to>`). After a restart:
  `docker start procintel-load-a procintel-load-b procintel-load-c`.
  The PC sleeping pauses them: 17 hours were lost on 16-17 December.
  State on 18 December, 11:00: steps 1 and 2 done (one award day of
  July-August 2025 left to retry); step 3 running. A network outage at 16:35
  on 17 December failed about 1,000 request and payment days; the later
  rounds retry them.
- After a Windows restart: start Docker Desktop, then
  `docker start docker-postgres-1 docker-opensearch-1 docker-keycloak-postgres-1 docker-keycloak-1`,
  wait for Postgres to be healthy (crash recovery took 30 s on 18 December),
  restart api, job-worker and platform-maintenance, and only then start the
  loading containers. Started earlier, they fail every day while the database
  recovers and use up their retries.
- Acts are grouped from their own references (`act_references`, migration 67).
  First live run, 17 December: 200,413 acts in 7 minutes, 108,369 new
  processes, 34 merges; 123,742 tenders now have a known winner and CPV.
  `procintel-relink` repeats it and refreshes the marts every three hours
  while the loading runs. Run of 18 December: 250,272 acts linked, 60,897 new
  processes, 747 merges in 11.5 minutes. `process_rollups` then failed to
  refresh on a contract claiming 1,000,000,000,000 bids; bid counts over four
  digits are now ignored, and the view was rebuilt (519,817 processes; awards
  from July 2025 to December 2026, every month well covered). **Remove that container when the scheduler starts**;
  the daily run does the same.
- TED for Greece is loaded to 15 December, and the queued ΓΕΜΗ lookups ran until
  the PC slept (about 700 left).
- Competitor web data copied from `procintel_candidate_20261201` for the 122
  companies whose ID and ΑΦΜ match: 64 websites, 652 facts, 2,442 filings,
  421 articles, 12 mentions.

When the workers have finished, in this order:

1. No `FAILED` or `PARTIAL` day without a later `SUCCEEDED` row in
   `connector_runs` for the three resume keys; otherwise start that worker again.
2. Switch the scoring trigger on again (command above).
3. Group the acts: `python -m services.ingestion.connectors.khmdhs.references link`
   (add `--dry-run` to see the effect first). No lookups needed; repeat it
   whenever more records are in. Then ΓΕΜΗ and Διαύγεια for the new suppliers
   and acts (`scripts/enrich_existing.py --date-from 2026-08-11 --date-to 2026-12-15`).
4. Refresh the marts, re-score all workspaces, rebuild the search indexes
   (`scripts/finalize_data_plane.py`).
5. Set `last_ingested_date` to 2026-12-15 for `KHMDHS/ALL/GLOBAL` and
   `TED/ALL/GR` in `source_cursors`.
6. Start `ingestion-scheduler` (daily at 02:30, ΜΕΦ off).
7. The scheduler can start once steps 1 and 3 of the loading are done; older
   history may still be loading then.
8. Recalibrate the newcomer odds (`scripts/backtest_bid_signals.py --calibrate`,
   commands in `docs/architecture/verdict.md`) whenever the loaded awards reach
   further back, at the latest when July 2025 is in. Until then the verdict uses
   only the newest months the last calibration covered. The file ships with the
   code: rebuild api, web, job-worker, platform-maintenance and the scheduler,
   then re-score.
9. Run `python -m services.competitors.bidder_scan` once the new award
   decisions are downloaded and linked to their tenders. Until then "who beats
   whom" rests on the 7,000 decisions loaded by August.
10. Re-measure the direct-award bands once requests and contracts are in for
    a later period (`scripts/backtest_direct_award.py --write`, see
    `docs/architecture/direct-award.md`); ship the JSON like the odds file.

Found on the way, to fix:

- Screens that slowed down as the database doubled (1.6 million acts), timed
  on 17-18 December while the loaders ran. Fixed on 18 December, results
  compared row by row with the old queries:
  - tender page, Competitors tab: 52-98 s, now 1-4 s;
  - map, clicking a region: 1-3 minutes, now 5-18 s.
  - tender page itself (`procurement_360` view): 20-120 s, now under 1 s.
    The view grouped all 1.7 million act identifiers for each page; it now
    reads only the tender's own. Applied to the live database on 18 December.
  Still slow: map points (`/v1/analytics/locations`, 12-17 s), the region list
  without a region (about 20 s), `/v1/analytics/opportunities` (14 s). Most of
  their time is reading every act from disk; precomputed tables would fix it.
- The Competitors tab's "likely competitors" counts any supplier of the buyer,
  so the Ministry of Finance or ΕΛΤΑ can appear for a cleaning tender. The bid
  report's "who will I face" (bid_signals) does not have this problem.
- Fixed 19 December, the false logouts. While the loaders ran, slow
  analytics queries filled the API's pool (SQLAlchemy's default 5 + 10);
  `/v1/workspace/me` then failed with 500 and the page sent the user to the
  login screen. Changes:
  - API pool 10 + 20 (`PROCINTEL_DB_POOL_SIZE`, `PROCINTEL_DB_MAX_OVERFLOW`;
    one API process, Postgres allows 100) and a 5-minute limit on any API
    query (`PROCINTEL_API_STATEMENT_TIMEOUT_MS`). Workers have their own
    engines and no such limit.
  - The session check (`apps/web/src/lib/auth-provider.ts`) retries a busy
    server after 1 s and 3 s; only a 401 sends the user to the login screen.
    `apps/web/e2e/session-check.spec.ts`.
  - Risk indicators: 30 s per indicator (`RISK_INDICATOR_SECONDS`), each in
    its own savepoint; a slow one is left out. On 19 December under the load,
    `historical_benchmark_deviation` and `procurement_fragmentation` took
    over 60 s, `high_buyer_concentration` 16 s, the rest under 10 s.
  - The home page asked for the opportunities list and the data-coverage
    summary every 15 s; now every 5 minutes. The coverage summary is cached
    for 10 minutes (`DATA_COVERAGE_CACHE_SECONDS`), and the API no longer
    waits for it at start-up.

- Fixed 19 December: demo entity `00000000-0000-0000-0000-000000000202` held
  ΔΕΗ's ΑΦΜ (090000045), so ΔΕΗ's awards showed as "ΑΛΦΑ ΚΑΘΑΡΙΣΜΟΙ ΙΚΕ".
  [scripts/data_fixes/2026-12-19_split_dei_from_demo_company.sql](scripts/data_fixes/2026-12-19_split_dei_from_demo_company.sql)
  moved everything ΔΕΗ's to its own entity (`77811df1-…`), keeping only the
  demo tender. Re-running it changes nothing. Run it on any database restored
  from before that date.
- Mistyped ΑΦΜ: 7,295 companies with awards or payments carry an ΑΦΜ that
  fails the check digit (19 December). Nothing is merged. The review list
  comes from `scripts/review_mistyped_afm.py`; 3,040 have one likely real
  company (same name, one digit off), about 1,350 need a look, 1,047 are
  foreign VAT numbers, 1,862 have no suggestion. The user decides; merging
  waits for that.
- Contract end dates are no longer shown as renewals: the Analytics card and
  the "Renewal signals" figure are gone, and the buyer page lists them as
  plain end dates. The API `/v1/intelligence/renewals` stays.
- Added 19 December, two parts of "is it worth bidding":
  - "Πριν την απευθείας ανάθεση" on the home page and the verdict rule
    `LIKELY_DIRECT_AWARD`: recent requests up to 60,000 euros net in the
    workspace's field, before any invitation. It reads the radar's
    `opportunity_scores`, so while the scoring trigger is off it is only as new
    as the last scoring run. `docs/architecture/direct-award.md`.
  - Migration 70 (`bid_cost`, `margin_pct` on `business_profiles`), applied to
    the live database and recorded on 19 December. With both filled in, the
    verdict's sixth answer "Αξίζει το κόστος;" and the Skip rules
    `COSTS_MORE_THAN_IT_EARNS` and `NOT_WORTH_COST` apply; empty, nothing
    changes. The main workspace has neither set.
  - All 12 workspaces re-scored on 19 December, 09:00-09:43: 268 of 491 stored
    verdicts are now `LIKELY_DIRECT_AWARD` (169 Go, 99 Consider), most of them
    requests that used to read "not announced yet".
- 19 December, the user's own company and AI key:
  - The main workspace's profile is now ITML (ΑΦΜ 800497651, ΓΕΜΗ
    125746003000, looked up and stored the same day): CPV families 72 and 48,
    no region, no keywords. The weed-clearing test profile it replaced is saved
    in `~/procintel-reviews/profile-before-itml-2026-12-19.json`.
  - The API reads `PROCINTEL_LLM_ENDPOINT`, `PROCINTEL_LLM_MODEL` and
    `PROCINTEL_LLM_API_KEY` from `infra/docker/.env` (the workbench's OpenAI
    key; never commit it). Model `gpt-5.4-mini`: the workbench's `gpt-5-nano`
    is retired and returns 404. Only document questions (`/ask`) use it so far.
  - In IT, about half of the direct-award rows are renewals, support or
    licences of a named product, which likely go to its current vendor; one
    was a call-off under a framework agreement. Measured and built the same
    evening (next item).
- 19 December, evening, pushed to `bid-intelligence-dec-2026` (9db3892,
  81fe3d0, ecd5370):
  - Repeat purchases (`services/analytics/repeat_purchase.py`,
    `docs/architecture/direct-award.md`, `docs/architecture/verdict.md`): a
    buyer buying again what it bought within 400 days (similar title) keeps
    its supplier: a newcomer wins 13% of repeats against 37% of other awards
    (CPV 72: 11% against 44%). Verdict rules `CURRENT_SUPPLIER`,
    `YOUR_REPEAT`, `FRAMEWORK_CALL_OFF`, `YOUR_BUYER`, `KNOWN_TO_BUYER`.
    Direct-award list: call-offs hidden, repeats last, the company's own
    awards marked "εσάς". Recalibrate with
    `scripts/backtest_repeat_purchase.py --write` after the history load.
  - Migration 71: `business_profiles.company_afm`, applied live. The main
    workspace's ΑΦΜ 800497651 links it to the ITML entity. A save from the
    web profile form still sends `classify: true` with empty keywords, which
    adds the classifier's keywords: save ITML's profile from the form only
    after fixing or accepting that.
  - Deployed (api, job-worker, platform-maintenance, web) and all 12
    workspaces queued for re-scoring; ITML's done at 18:16 with 31
    `CURRENT_SUPPLIER` verdicts. ITML's direct-award list: 380 requests, 314
    open first, 66 "probably the current supplier" after them.
  - AI requirement reading, "Can I bid?" (`services/intelligence/requirement_reader.py`,
    `docs/architecture/requirement-reading.md`): trial of 20 open IT tenders
    (30 ΚΗΜΔΗΣ notices, 2,383 pages), $0.03 a tender, 42 of 43 checked terms
    found; review sheet `~/procintel-reviews/requirements-trial-2026-12-19.csv`.
- 19 December, night, pushed to `bid-intelligence-dec-2026`: the reading in
  the product ("In the product" in `docs/architecture/requirement-reading.md`).
  - Migration 72 `tender_requirement_readings`, applied live and recorded.
  - Opening a tender asks for a reading (`/v1/requirement-readings/{id}`);
    the job worker downloads the ΚΗΜΔΗΣ notices and reads them, and reads
    ahead Go/Consider tenders with more than 3 days left, at most 40 a day
    per workspace with a company ΑΦΜ (only ITML has one).
  - Panel "Μπορώ να συμμετέχω;" on the tender page; the verdict names the
    terms to confirm; the bid checklist extract uses the reading;
    certificates in the certificate register count as met.
  - The model must now fill the participation guarantee and turnover.
  - Deployed (api, job-worker, platform-maintenance, web). First read-ahead
    for ITML: 35 tenders read, about $0.77. Production compose gives the
    worker ClamAV, the document volume and the AI settings.
  - Deploying while the history load runs: the API's start-up warm-up
    (`analytics.data_coverage`) took up to 4 minutes, longer than compose
    waits for its health check, so `up -d api job-worker ...` left the
    others created but not started once. Start `api` alone, wait until
    healthy, then the rest. `docker.exe` failed with a WSL socket error that
    evening; the Linux `docker` client worked.

## Competitor web and media intelligence — 16 December

Finished and validated on `procintel_candidate_20261201`; committed on branch
`bid-intelligence-dec-2026` (not pushed). Design and
rules: [web-intelligence.md](docs/architecture/web-intelligence.md).

- Company page: new section "Παρουσία στο διαδίκτυο" with:
  - the website and how it was verified;
  - certifications, offices, named public clients, services and social pages,
    each linked to its source page;
  - ΓΕΜΗ filings and fiscal years;
  - media mentions, with category and snippet.

  Bid report: each likely competitor links to its company page and shows a
  verified-site badge, its certifications, press mentions and disputes.
- Daily cycle: web intel runs last in `run-daily`/`run-once` (`--no-web-intel`
  to skip). Budgets are `DAILY_WEB_INTEL_{FEEDS,WEBSITES,MEDIA_SEARCH,FILINGS}`
  (true/40/15/40), in `docker-compose.yml` and `.env.production.example`.
  Nothing runs until the scheduler is restarted (data freeze).
- Fixed after viewing real data:
  - ΓΕΜΗ filing years were application-type labels: 432 filings said "2019"
    and 224 said "2016";
  - auditor elections counted as financial statements;
  - accessibility-toolbar headings were stored as services;
  - the daily website and media-search parts kept picking the same top
    companies, those with only a gmail address or already searched, and would
    never have moved down the list;
  - two false press matches: a lower-case phrase and a foreign company of the
    same name ("Delta Medical Est"). The matcher now rejects both, and the two
    stored mentions were deleted.

  `python -m services.web_intel.cli reclassify-filings` corrected the
  candidate's 2,324 filings. deltamedical.gr was re-crawled.
- Tests:
  - `tests/unit/test_web_intel_{daily,filings}.py` and a widget-heading test
    added;
  - `tests/integration/test_web_intel_db.py` (repeatable on one database);
  - `apps/web/e2e/web-intel.spec.ts` (API mocked).
- Open, before release: retention, a correction workflow, a review of the
  publishers' terms (DPIA). Retry e-thessalia/kozan; cretalive blocks bots.

## Data rebuild in progress — 1 December (read first)

Following [data-plane-rebuild.md](docs/runbooks/data-plane-rebuild.md). The app
still runs on `procintel` (migration 44, data to 4 August); all work below goes
into the candidate database `procintel_candidate_20261201` (migration 63).

- Backup: `~/procintel-backups/procintel-20261201T145741Z.dump` plus globals and
  `.sha256`; restore verified (identical counts).
- Data frozen on 1 December at the product owner's request: all crawl and
  enrichment containers are stopped; development continues on the candidate.
  Award history in it is essentially June–August 2026 (5,284 / 1,408 / 1,164
  awards a month), so the winnability verdict reports "insufficient history"
  (needs 12 covered months). 17,532 recently crawled acts have no lifecycle
  grouping yet. To resume: the fast crawl (`khmdhs.cli backfill --no-adam-chain
  --no-alerts`, one-day windows, resume keys `fast-<from>-<to>`), then
  `scripts/enqueue_adamchain_jobs.py` + `drain_enrichments.py --provider
  KHMDHS_ADAMCHAIN`; re-processing resumes with `--start-after
  4252048d-c076-4b95-becd-c6724cad6260`.
- Lessons: inline adamChain resolution keeps a transaction open across HTTP
  calls (about 12 records a minute, workers block each other); the fast crawl
  runs at about 790 a minute. ΚΗΜΔΗΣ publishes roughly 6,000–8,000 records a
  day. Container DNS fails intermittently on this WSL host.
- When the crawl is done: rebuild the scheduler image, run one more
  `reprocess_khmdhs_raw.py --all` over container-crawled records (bid counts),
  refresh marts, run `finalize_data_plane.py` and the search build, check the
  runbook's acceptance list, then switch `DATABASE_URL` for api, scheduler,
  job-worker and platform-maintenance to the candidate, rebuild job-worker and
  platform-maintenance images, and start the scheduler.
- Backtest: `scripts/backtest_bid_signals.py` compares verdicts with actual
  outcomes. On the frozen data every verdict is UNKNOWN by design (history
  check); rerun it once two or more years of awards are loaded.
- New code (uncommitted): `process_rollups` mart, `services/analytics/bid_signals.py`
  wired into the bid report, `scripts/reprocess_khmdhs_raw.py`, bid counts in the
  ΚΗΜΔΗΣ normaliser, ΑΝΑΠΤΥΞΗ timeout 90 s. Tests: 713 unit/contract and 108
  integration passed on a fresh database.

## Bid intelligence backlog — 1 December

The product owner set the goal: help an SME owner decide whether a tender is
worth bidding on and how to win it. ProcIntel is not a political tool. The
earlier "network intelligence" draft (ownership, decision roles, events) was
rewritten around that goal; the file keeps its name:
[network-intelligence-functional-backlog.md](docs/roadmap/network-intelligence-functional-backlog.md).
Its centre is a one-page Bid Decision Brief with a verdict (Go, Go with partner,
Consider, Skip) built from base rates: incumbents, newcomer win rates, bids per
tender, price to win, buyer payment speed, contract changes, regional strength,
partner finder, an upcoming-tender pipeline, signers in their public role, and
event analysis. The boundary is political attribution (never), not people or
events. Documentation only; nothing is implemented.

Measured on 1 December: the local data is too thin for the brief (3% of
contracts name a supplier; 1 of 49,213 processes has a CPV), but fresh ΚΗΜΔΗΣ
records carry supplier ΑΦΜ, CPV, amounts and bid counts for every award and
contract. Stage 0 (re-process raw records, fill lifecycle placeholders, rollups)
comes first. The ΓΕΜΗ API key is in `infra/docker/.env` (git-ignored) and was
verified live. Resume with section 12 of the backlog.

## Municipal direct-award research — 1 December

Reviewed the user's Aftodioikisi article and related coverage against official
statements and the current analytics implementation. This was research only;
no analytics rules or application behavior were changed.

- The original article returned HTTP 403. Indexed republication of the
  27 November report describes consideration of restrictions on repeated direct
  awards to the same supplier, without specifying a final cap or commencement
  date. Do not treat the reported proposals as enacted rules.
- The Prime Minister's official 24 November statement specifically proposes AI
  support for spotting repeated awards to the same company for an object larger
  than the direct-award scope. KEDE's 19 November response emphasizes lawful
  recurring needs and disputes treating multi-year totals as proof of wrongdoing.
  These statements need to remain attributed; neither replaces the applicable
  legislation for a particular procurement.
- Existing `services/analytics/risk_indicators.py` implements supplier
  concentration, repeated contractor awards, near-threshold awards and possible
  fragmentation. It deliberately presents screening indicators, with definitions,
  confidence, sources and limitations, rather than legal findings.
- Concrete gap: `procurement_thresholds()` uses a flat configurable benchmark
  list (`30000,60000,140000,221000,443000,5382000`), with no effective dates,
  authority type or contract category. Several benchmarks differ from the
  Commission's 2026–27 EU thresholds (ordinary sub-central supplies/services:
  EUR 216,000; utilities supplies/services: EUR 432,000; works: EUR 5,404,000).
  EU applicability thresholds and Greek direct-award limits serve different
  purposes. Historical records must retain the rules applicable to their dates.

Recommended next scope, if implementation is requested:

1. Add a sourced, effective-dated threshold registry with buyer/contract/procedure
   context and explicit handling of missing classification, currency and tax basis.
2. Refine direct-award monitoring by municipality, supplier, period and CPV;
   distinguish low-value direct awards from emergency negotiated procedures and
   deduplicate linked publications before counting contracts or summing values.
3. Make alerts reviewable through source decisions, contract timelines and the
   matched rule; retain human review and distinguish related purchases from
   independent recurring needs. Ownership-link analysis can follow later when
   verified public data is available.

Sources:
- User article: https://www.aftodioikisi.gr/ota/dimoi/apeytheias-anatheseis-dimon-to-skeptiko-tis-kyvernisis-gia-koftes/
- Indexed republication: https://xiromeronews.blogspot.com/2026/11/blog-post_838.html?m=0
- Official PM statement: https://www.primeminister.gr/2026/11/24/39805
- KEDE response: https://kede.gr/8-alitheies-gia-tis-apeftheias-anatheseis-stous-dimous-os-edo-me-to-laikismo/
- Commission thresholds: https://single-market-economy.ec.europa.eu/single-market/public-procurement/legal-rules-and-implementation/thresholds_en

## Running locally — 1 December

ProcIntel has been started at **http://localhost:3000** using the existing
Docker volumes and database `procintel_candidate_20260807` (529,564 procurement
act records). Docker Desktop must remain running. This is a local deployment;
no staging/production deployment or paid-provider activation was performed.

- Rebuilt the web, API, job-worker and platform-maintenance images from the
  current worktree. Applied migrations 58–62 successfully using the tracked
  runner; the existing database now records all 62 migrations.
- Running: PostgreSQL/PostGIS, OpenSearch, Keycloak and its database, Mailpit,
  API, web, job-worker and platform-maintenance. The daily ingestion scheduler
  remains stopped; starting the app did not refresh historical source coverage.
- Web login page, API readiness/database connection and the web-proxied workspace
  endpoint respond HTTP 200. OpenSearch responds HTTP 200. Browser sign-in using
  the documented local demo account reaches the dashboard successfully. Authenticated
  procurement search returned a record with HTTP 200; no browser JavaScript errors
  occurred during the sign-in/dashboard/search check.
- Keycloak uses **http://localhost:8081** in this installation, as configured in
  `infra/docker/.env`; port 8080 in example commands/tests is not this instance.
- Local demo account: `demo@procintel.local` / `ProcintelDemo!2026`.
- Docker/WSL stopped during the first startup attempt. Restarting Docker Desktop
  restored the stack; PostgreSQL took about 90 seconds to recover before accepting
  connections. The Compose dependency wait had to be rerun after recovery.

Restart the already-built local stack after starting Docker Desktop:

```bash
cd /home/projects/llmdi/procintel
docker compose --env-file infra/docker/.env -f infra/docker/docker-compose.yml \
  up -d --no-build postgres keycloak-postgres opensearch mailpit keycloak \
  api web job-worker platform-maintenance
```

If the database is recovering after an interrupted shutdown, let recovery finish
and rerun the command if its dependency wait times out. All worktree changes
remain uncommitted. The next local validation is a complete workflow walkthrough
beyond the startup/sign-in checks.

## Where work stopped

The seven prioritized feature areas have been implemented locally. Work resumed
on 30 November with a readiness review and regression fixes. The user explicitly
chose **local testing for now**; do not assume staging or production activation is
requested. Production deployment and provider activation have **not** been
performed. No live Stripe charges, CRM writes or emails were sent during testing;
external providers were mocked.

Repository: `/home/projects/llmdi/procintel` (a separate Git repository inside
`/home/projects/llmdi`). Branch: `main`. HEAD at handoff:
`800f9fc fix(ci): validate production compose`.

Changes are unstaged and uncommitted. The worktree also contains existing changes
from before this feature task, including migrations 56–57 and the previous audit
fixes. Preserve those changes when reviewing or preparing commits.

## Completed on 30 November

- Added the missing production `platform-maintenance` service. It waits for
  migrations, runs with `procintel_app`, and shares the API's `.env.production`
  provider settings. Added missing CRM/support/embedding settings and worker
  interval/batch controls to the example environment file.
- Fixed production billing redirect origin to use the public HTTPS hostname.
  Fixed the API host allowlist to accept the internal `api` hostname and local
  readiness probes, while continuing to reject unexpected hostnames.
- Hardened historical backfill: handles JSON null/scalar fields, includes
  records containing only lots, repairs partial unversioned line imports, and
  skips whitespace-only PDF pages so batches terminate. Locks acts/pages with
  `SKIP LOCKED` to cooperate with concurrent writers.
- Added an integration regression covering these cases under the production
  database role, including locked-row skipping, later recovery and repeat runs.
- Corrected the public Stripe webhook URL in the runbook to
  `/api/v1/commercial/webhooks/stripe` (the direct API path remains `/v1/...`).
  Documented production worker startup/backfill and corrected stale local
  instructions that discouraged rerunning the tracked migration runner.

At the end of 30 November, the next step was a local app walkthrough once the
local service stack became available. Docker was then unavailable; the 1 December
startup above resolved that blocker. Provider sandbox checks, production deployment and historical production
backfill remain separate later work; no production credentials are needed for
the existing mocked local regression suite.

## External-integration fixes, 1 December

A review of every external integration found and fixed:

- TED eForms lots: winners were never resolved because organisation IDs sit in
  `cac:PartyIdentification/cbc:ID`; the old test used a simplified shape.
- Alert email: per-recipient receipts (`email_deliveries`, migration 63) stop
  duplicate digests on retry; 5xx-rejected addresses are not retried; email,
  Slack and Teams use readable text (`services/alerts/formatting.py`).
- Teams: Adaptive Card payload for Workflows webhooks instead of MessageCard.
- CRM sync: jobs are leased and committed one at a time; no row locks are held
  during HubSpot/Salesforce calls; a pulled stage is applied only if the
  workspace did not change meanwhile; rotated tokens are kept per job.
- Web proxy: one shared token refresh per refresh token; an identity-provider
  outage returns 503 and keeps the session instead of logging the user out.
- Webhooks and document downloads connect to the validated IP (DNS rebinding).
- Stripe: choosing another plan expires the abandoned checkout session.
- JWKS: refresh cooldown, hourly reload, and non-RSA/encryption keys skipped.
- Bid reminders: EMAIL uses SMTP unless a relay URL is set; webhook bodies are
  signed with `BID_REMINDER_WEBHOOK_SECRET`.
- `services.alerts.cli retry-webhooks` now runs per tenant (RLS); date-form
  `Retry-After` is parsed; VIES permanent faults are not retried and SOAP
  values are escaped.

Unit/contract suite: 702 passed. New DB tests (email receipts, checkout
switching) are written but were not run: no PostgreSQL was available.

## Implemented, in priority order

| Priority | Feature | Implementation and practical scope |
| --- | --- | --- |
| 1 | Framework notifications | A tenant-scoped sweep creates deduplicated expiry inbox alerts; optional email uses retryable daily digests. Lead time and email controls are in the framework UI. Unwatching deactivates the generated rule. |
| 2 | Billing lifecycle | Transactional Stripe event receipts, current-state reconciliation, renewals/payment failures/cancellation/plan changes, checkout reuse and hosted billing portal. Price IDs determine the plan. Expired trials cannot consume entitlements. Legacy canceled accounts can resubscribe. |
| 3 | Lot ingestion | Source-linked lots with CPVs, suppliers, values, currencies and evidence; KHMDHS explicit lot links and TED XML parsing. Real eForms signed-tender/party/company references are resolved. Lot process links follow later assignment/merges. An official XML import CLI is included. |
| 4 | Unit-price comparisons | Canonical line items, safe unit conversion, net unit-price calculation and a process-page comparison view. Comparison requires exact description/CPV/unit/currency/tax basis, at least three other processes, and one latest eligible contract per process. |
| 5 | Native CRM | Tenant-specific HubSpot/Salesforce connections with encrypted credentials, optional OAuth refresh, unique external-ID upserts, retries and stage synchronization in both directions. Concurrent stage edits become explicit conflicts. Title/budget/due date flow outward. Settings and bid-workspace controls are included. |
| 6 | Document retrieval/extraction | Page-cited chunks, optional embedding batches, hybrid ranking with lexical fallback, PDF-coordinate and delimited-text table candidates, and table-header-aware requirements. Re-extraction invalidates embeddings. Tables and retrieval methods are visible in the UI. |
| 7 | Support workflow | Ticket conversations, agent assignment, private staff notes, status changes, escalation, resolve/reopen, stale-update protection and overdue-SLA escalation. Cross-tenant support requires a separate configured subject allowlist. |

## Validation completed

- Full Python unit/contract suite: **687 passed**, rerun on 30 November.
- Selected PostgreSQL integration suite: **9 passed**, rerun on 30 November,
  including seven feature scenarios plus the existing framework and opportunity
  lifecycle regressions.
  Coverage includes duplicate expiry alerts, billing redelivery and older-account
  resubscription, lot process assignment, currency-isolated unit comparisons,
  CRM round-trip/conflict/RLS behavior, semantic search scope and invalidation,
  support private notes/stale updates, backfill and idempotent bulk XML import.
- Desktop/mobile Playwright feature tests: **4 passed on 27 November**. These use mocked HTTP
  responses and cover billing-portal navigation, support replies/resolution and
  CRM connection setup/credential clearing.
- Python lint and compilation passed on 30 November; `git diff --check` passed.
- TypeScript, frontend lint and the final production build passed on 27 November after the last
  UI adjustments. The final targeted Python rerun also passed: **27 tests**.
- Compose YAML parsed and the new worker/API settings were checked. On 30 November,
  container startup was not tested because Docker was unavailable. The development
  Compose stack was built and started on 1 December, as described above; production
  Compose startup has not been tested.
- On 30 November, an ASGI check using the production host allowlist verified
  `/health` accepts the public hostname, `api`, `localhost` and `127.0.0.1`, and
  rejects an unexpected hostname. This is not a container/network startup test.

The 30 November test harness applied the tracked migration runner to the isolated
test database, passed all selected tests and stopped its PostgreSQL server on exit.
No frontend code changed during this continuation, so the previous browser/build
checks were not repeated.

The browser run caught and fixed an initial-loading crash: Refine can supply an
empty object before list data arrives, so CRM connections and support queue now
guard with `Array.isArray`. A failing support test locator was corrected to use
the accessible combobox role; all four browser tests subsequently passed.

## Main files to review

- `db/migrations/58_watch_notifications_billing.sql`
- `db/migrations/59_lots_and_unit_prices.sql`
- `db/migrations/60_native_crm.sql`
- `db/migrations/61_document_hybrid_retrieval.sql`
- `db/migrations/62_support_conversations.sql`
- `db/migrations/63_email_delivery_receipts.sql` (1 December integration fixes, below)
- `services/alerts/frameworks.py`, `services/product/billing.py`
- `services/ingestion/line_items.py`, `services/ingestion/connectors/ted/bulk.py`
- `services/analytics/unit_prices.py`, `services/bids/crm.py`
- `services/documents/retrieval.py`, `services/documents/tables.py`
- `services/product/maintenance.py`
- `apps/api/routers/crm.py`, `apps/api/routers/support.py`, and the modified
  commercial/framework/process/document-intelligence/bid routers.
- `apps/web/src/components/crm-settings.tsx`, `support-inbox.tsx`, `lot-prices.tsx`,
  and the corresponding modified existing components.
- `tests/integration/test_platform_completion_db.py`
- `tests/unit/test_billing_lifecycle.py`, `test_line_items.py`,
  `test_native_crm_and_document_retrieval.py`
- `apps/web/e2e/platform-completion.spec.ts`
- `infra/docker/docker-compose.yml`: new `platform-maintenance` service and
  provider environment variables. `pyproject.toml` now directly declares cryptography.
- `infra/docker/docker-compose.production.yml`, `infra/docker/.env.production.example`:
  production worker, redirect origin, host allowlist and provider settings.
- `docs/runbooks/platform-features.md`, `release.md`, `local-dev.md`, `README.md`:
  activation and resume instructions.

## What remains before use in a real environment

1. Review the combined worktree and prepare appropriate commits without dropping
   pre-existing work. Nothing has been staged, committed, pushed or deployed.
2. Apply migrations through 63 using the migration runner on the intended target
   database, then deploy the updated API/web/maintenance worker together.
3. Configure SMTP for opted-in email delivery; Stripe secrets, plan prices,
   webhook events and hosted portal; the same persistent CRM encryption key on
   API and worker; trusted support subject IDs; optional embedding settings.
4. Connect real CRM accounts and provision their unique external-ID properties
   and stage mappings. Salesforce needs a submission due date or the explicit
   CRM close-date field. Connection setup currently accepts provider credentials;
   it does not implement an OAuth authorization/consent redirect wizard.
5. Backfill parsed historical line items and document chunks. Import official TED
   XML for historical lot detail; flat Search API arrays cannot recover supplier
   associations. Old PDF text can be chunked immediately; coordinate table
   extraction requires reprocessing the original PDFs.
6. Verify provider behavior in sandbox/staging accounts, especially Stripe portal
   plan switches/payment failures and each organization's CRM stage IDs. Run the
   container stack once Docker is available.
7. If AWS is chosen later, update `infra/terraform/main.tf`: it currently has no
   platform-maintenance task/schedule and does not inject the new native CRM
   encryption, support allowlist or embedding settings. The Compose deployment
   wiring has been updated; the Terraform runtime still needs corresponding changes.

For v1, prioritize a connected local user journey (login/onboarding, search,
process details/documents, bid workspace, alerts and support), then the fresh-data
acceptance slice described in the release runbook. The existing mocked browser
tests and selected database regressions do not replace these full-stack checks.

Operational detail, exact environment variables, scope limitations and provider
documentation are in [`docs/runbooks/platform-features.md`](docs/runbooks/platform-features.md).

## Resume commands

```bash
cd /home/projects/llmdi/procintel
git status --short
git diff --stat

# Unit/contract tests include local sockets and need sandbox permission if restricted.
env -u DATABASE_URL .venv/bin/pytest tests/unit tests/contract -q --tb=short

# Use only an isolated test database for integration tests.
.venv/bin/pytest tests/integration/test_platform_completion_db.py \
  tests/integration/test_framework_workflow_db.py \
  tests/integration/test_opportunity_lifecycle_filters_db.py -q --tb=short

cd apps/web
npm run build
PLAYWRIGHT_BASE_URL=http://127.0.0.1:3317 \
PLAYWRIGHT_WEB_COMMAND='npm run dev -- --hostname 127.0.0.1 --port 3317' \
npm run test:e2e -- e2e/platform-completion.spec.ts
```

Temporary PostgreSQL test tooling exists under `/tmp/procintel-review-pg/`.
`bash /tmp/procintel-review-pg/run-tests.sh` starts PostgreSQL 16 on port 55438,
applies migrations to `procintel_review_test`, runs the selected integration and
full unit/contract suites, and stops PostgreSQL on exit. It requires local socket
permission. The last run exited successfully and stopped the server. `/tmp` may
not survive a restart; use another isolated PostgreSQL/PostGIS test database if needed.

Production activation commands, **after choosing/configuring the intended environment**:

```bash
./db/run_migrations.sh
python -m services.product.maintenance backfill --limit 500
python -m services.product.maintenance run-forever --interval 300
python -m services.ingestion.connectors.ted.bulk --xml notices.xml --raw-root ./raw
```

Repeat the bounded backfill until both returned counts are zero. The Compose
maintenance service already runs the recurring worker, so a separate supervisor
process is unnecessary when using that service.
