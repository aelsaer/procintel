# Web intelligence: competitor websites, media and ΓΕΜΗ filings

What the public web says about the companies that win public contracts, so an
SME deciding whether to bid can see who it is up against: the rival's own
website (certifications, offices, the public bodies it names as clients, its
services), news coverage (awards, projects, disputes), and its ΓΕΜΗ filings
(financial statements, board, capital, statutes).

Code: `services/web_intel/` (collection), `services/analytics/web_presence.py`
(read model), `GET /v1/companies/{id}/web-intel` (API),
`apps/web/src/components/company-web-intel.tsx` (company page) and the rival
list in `apps/web/src/components/bid-report-panel.tsx`. Tables: migration
`db/migrations/65_web_intelligence.sql`.

Backlog items: WEB-01–03, MED-01–02, C-03, R-04, R-05
(`docs/roadmap/network-intelligence-functional-backlog.md`).

## 1. Which companies

Only companies that have **won** public contracts are looked at: the
suppliers in `process_rollups`, most wins first. `process_rollups` is a
materialised view, so the analytics marts must be refreshed first
(`services.analytics.refresh.refresh_all_marts`); the daily cycle does this.

Sole traders are never matched in the press, because their registered name is a
person's name (see §4).

## 2. Websites

**Discovery (WEB-01).** In order:

1. the website the company declares in ΓΕΜΗ (`GEMI_WEBSITE`);
2. the domain of its ΓΕΜΗ e-mail address, unless it is a free mail provider
   (`GEMI_EMAIL_DOMAIN`);
3. an address entered by hand (`MANUAL`), which replaces the other two.

The backlog's third option, a web search, is not built.

**Fetching** (`fetch.py`, `PoliteFetcher`). Every request:

- is checked against robots.txt for `ProcIntelBot`. If robots.txt can't be
  read (a server error, 401/403, or the site is unreachable), the site is not
  crawled;
- waits at least 3 s, or the site's Crawl-delay if longer (capped at 30 s),
  since the previous request to the same site (www. and bare domain count as
  one site);
- waits at least 3 s since the previous request to the same IP address.
  Publishers behind one Cloudflare address answered 403 to requests a second
  or two apart for different sites;
- after a 429, a 503 or a bot-protection 403, sends nothing more to that site
  for the rest of the run;
- goes only to a public address, pinned so DNS cannot change between the check
  and the connection. Redirects are followed by hand, and each hop is checked
  again, robots.txt included;
- stops reading at 1.5 MB;
- identifies itself as `ProcIntelBot/1.0 (+https://procintel.gr/bot)` and
  carries no personal contact details;
- verifies TLS normally. The only addition is Let's Encrypt's public
  intermediates, for servers that omit theirs (`packages/source_clients/tls.py`).

**Crawl.** The home page, then up to 7 same-site pages chosen by link text and
path (about, services, references/projects, certifications, contact). Pages
are parsed with the standard library. Pages are **not stored**: only the facts,
each with the URL it came from and a quote of up to 200 characters.

**Facts** (`facts.py`, table `company_web_facts`):

| Type | How it is found |
|---|---|
| CERTIFICATION | ISO standards, other named schemes, Greek contractor registers (ΜΕΕΠ, ΜΗΤΕ, ΜΗΜΕΔ) |
| OFFICE | A postcode written as an address that exists in the Greek postcode table, mapped to NUTS-3 |
| REFERENCE | A public body named on the page that matches a buyer in our data (linked to that buyer) |
| SERVICE | Short headings on a services or products page. Headings of accessibility toolbars and cookie banners are ignored |
| SOCIAL_PROFILE | Links to the company's own Facebook, LinkedIn company, Instagram, YouTube or X page |

A fact missing from the next successful crawl stops being current
(`is_current = false`); it is kept with its first and last sighting dates.

**Verification.** A site counts as the company's only if:

- `AFM_ON_SITE`: the company's ΑΦΜ appears on a page read;
- `REGISTRY_DECLARED`: the company declares the address in ΓΕΜΗ;
- `NAME_ON_SITE`: the registered name, without its legal form, appears on a
  page read.

Otherwise the site is `UNVERIFIED`. Facts from unverified sites are shown on
the company page under that label and are **never used in signals**.

**Refresh:** a site is read again 30 days after its last crawl. Each run takes
the next companies in line, most wins first. Companies whose only address is
a free mailbox are passed over before the run's limit is counted, so they
never take a place.

## 3. ΓΕΜΗ filings

`filings.py` reads the company's public document list from the ΓΕΜΗ OpenData
API (same key and limit of 8 requests a minute as the registry lookups). Each
decision becomes one row in `company_filings`: kind, fiscal year (financial
statements only), dates and the official download link (https only).

- **Kind** is decided by the filing's subject. The summary is used only when the
  subject names no kind. It is often ΓΕΜΗ's name for the application type, and
  the statements and the auditor election filed with them share that name.
  An auditor election is `OTHER`. A statutes amendment whose free-text summary
  changes the share capital is `CAPITAL`.
- **Fiscal year** is the year before the decision date, because a general
  meeting approves the previous year's statements. If there is no decision
  date, the registration date is used. A year in free text ("… χρήσης 2014")
  is taken instead when it is within three years of the decision. Application
  types such as "Ισολογισμός Χρήσης 2019 και μετά" name the first year the
  type applies to, not the year filed, so their years are ignored.
- **Summary** is kept for financial, capital and statutes filings only. Board
  filings name people, so only their subject label is kept; the structured
  ΓΕΜΗ person records already hold the roles.

`python -m services.web_intel.cli reclassify-filings` re-applies the current
rules to stored rows (from the subject, summary and dates kept). It was run on
the candidate database on 16 December 2026: of 2,324 filings, 326 changed kind
(292 of them auditor elections that had been counted as financial
statements) and 613 got a corrected fiscal year (432 had been stored as 2019
and 224 as 2016, the years in application-type names).

## 4. Media

**Sources** (`media.py`, `MEDIA_SOURCES`): national (ΕΡΤnews, Ναυτεμπορική),
sector (Υποδομές, Αυτοδιοίκηση) and regional publishers. Each source's feed
(and, where its site search answers in RSS, that search) was checked against
robots.txt for our user agent before it was added. Status on 15 December 2026:

- 6 of 9 feeds readable;
- cretalive.gr blocks all automated requests;
- e-thessalia.gr and kozan.gr answered 403 after test traffic and are to be
  retried with slower pacing.

**Two ways in:**

- *feeds*: new articles from every feed each day. When the feed carries only a
  summary, up to 40 article pages per publisher per run are read for matching;
- *search*: the publisher's own search for the next winners in line, most
  wins first. A company searched at any publisher in the last 30 days waits
  for the next window, and publishers that failed for it are retried then.
  Companies without a usable name are passed over, so the search keeps moving
  down the list. A search result counts only if the company's name is found
  in the article itself.

**Matching.** Each company has aliases: its ΓΕΜΗ distinctive title, and its
registered name without the legal form. An alias is dropped if it is:

- too short or too common;
- claimed by two companies (then it is dropped for both);
- a name that reads like a person's, unless a legal form follows it in the
  text.

A match is also dropped if:

- it is written entirely in lower case ("TALOS digital system" is not DIGITAL
  SYSTEM Ε.Ε.);
- it is followed by another country's company form ("Delta Medical Est" in
  the Emirates is not Delta Medical SA), unless the company's own name
  carries that form.

Confidence is 0.85–0.9 for multi-word names and 0.7–0.8 for a single
distinctive word, depending on how it is written. Only mentions with
confidence ≥ 0.7 are shown or counted.

**Category** (MED-02) comes from words in the headline first, then in the text
around the match: AWARD, PROJECT, DISPUTE, CORPORATE, OTHER. Words decide the
category; no model is used.

**Stored:** article title, link, publisher, date, the publisher's own summary,
and a snippet of up to 300 characters around the match. Article bodies are read
for matching and not stored.

## 5. How it is used

- **Bid signals** (`services/analytics/bid_signals.py`, W-06 likely
  competitors). From verified sites only:
  - R-04: an office in the tender's region, as listed on the company's own
    site, is a reason in the regional rating;
  - R-05: coverage by a regional publisher of the tender's NUTS-2 is another
    reason.

  The rival entry also carries the verified website, the certifications and
  media counts (mentions, in region, disputes). Media counts only include
  articles published **before the tender date**, like every other signal.
  Media alone never decides a verdict.
- **Bid report** (`bid-report-panel.tsx`). Each likely competitor links to its
  company page and shows:
  - "επιβεβαιωμένος ιστότοπος" (verified website);
  - its certifications;
  - press mentions;
  - disputes, in red.
- **Company page** (`company-web-intel.tsx`). Shows:
  - the website, with how it was found and how it was verified;
  - each group of facts, with a link to the page it came from and its quote
    on hover;
  - ΓΕΜΗ filings and the fiscal years with financial statements;
  - the latest 20 media mentions, with category and snippet.

  Links whose address came from crawled pages are shown only if they are
  http(s).

## 6. Running it

Daily, as the last step of `services.ingestion.orchestration.cli run-daily`
(and `run-once`), after alerts and delivery so slow sites never hold them up.
`--no-web-intel` skips it; `run-forever` never runs it. Budgets per run
(`services/web_intel/daily.py`; 0 switches a part off):

| Variable | Default | Part |
|---|---|---|
| `DAILY_WEB_INTEL_FEEDS` | true | Publisher feeds |
| `DAILY_WEB_INTEL_WEBSITES` | 40 | Companies whose site is due (not read in 30 days) |
| `DAILY_WEB_INTEL_MEDIA_SEARCH` | 15 | Companies searched at each publisher with site search |
| `DAILY_WEB_INTEL_FILINGS` | 40 | Companies with no filings stored yet (needs `GEMI_API_KEY`) |

Each part runs on its own, so a failure in one does not stop the others, and
each company or article is written in its own short transaction. With the
defaults a run takes roughly 15–25 minutes, most of it waiting between
requests.

By hand:

```bash
python -m services.web_intel.cli websites --limit 50 [--entity-id UUID] [--refresh-days 30]
python -m services.web_intel.cli feeds [--source ertnews.gr]
python -m services.web_intel.cli media-search --limit 50
python -m services.web_intel.cli filings --limit 50 [--refresh]
python -m services.web_intel.cli reclassify-filings
```

## 7. Personal data, retention and DPIA

The data is about companies, but people appear in it: a manager quoted on a
website, a person named in an article snippet, board filings. What is in
place, following the product spec's section 41.2:

- **Minimisation:**
  - no page or article bodies are stored, only short quotes and snippets
    around a company match;
  - board filings keep no summary;
  - sole traders are never matched in the press;
  - no person is linked to a company from a name match. The press links people
    to a company only as a sourced mention, and a registry person only after
    confirmation (backlog C-06).
- **Provenance:** every fact and mention keeps its source URL and the date it
  was seen. Every crawl keeps its outcome (`company_websites.status`,
  `last_error`).
- **No political attribution**, no inferred relationships, no "suspicion"
  scores (backlog §9).

Still open, and to settle in the DPIA before release:

- **Retention is not enforced yet.** Proposal:
  - remove facts not seen for 12 months;
  - remove media snippets after 3 years (keep title, link and date);
  - keep filings while the company is active in our data.
- **Correction process:** a company or person asks for a fact or mention to be
  corrected or removed. `MANUAL` website entries cover a wrong site, but there
  is no screen or workflow for this yet.
- **Publishers' terms:** feeds and site search were checked against robots.txt.
  Their terms of use should be reviewed before commercial release.

## 8. Known limits

- Coverage follows ΓΕΜΗ. A company is crawled only if its ΓΕΜΗ record gives a
  site or a corporate e-mail, and most winners have not been looked up in ΓΕΜΗ
  yet.
- Services are headings, so marketing headings can slip in. Certifications and
  offices depend on how the site writes them. Sites built entirely in
  JavaScript show little to a parser that does not run scripts.
- Matching works on names. A company widely known by an acronym that is not
  its ΓΕΜΗ distinctive title is missed.
- Filing kinds and years are rules on ΓΕΜΗ's text. New application-type wording
  may need a rule. Run `reclassify-filings` after changing the rules.

## 9. Tests

- Unit: `tests/unit/test_web_intel_{fetch,extract,media,filings,daily}.py`.
- Database: `tests/integration/test_web_intel_db.py`. It covers:
  - targets, idempotent writes and current facts;
  - the read model (verified sites only, media before the tender date);
  - reclassification;
  - the API endpoint.

  It can run again on the same database.
- Browser: `apps/web/e2e/web-intel.spec.ts`, company page on desktop and
  mobile, with the API mocked.
