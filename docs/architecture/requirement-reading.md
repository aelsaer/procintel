# Reading a tender's participation terms ("Can I bid?")

`services/intelligence/requirement_reader.py` reads the participation terms of
one tender with the AI model and compares them with what is known about the
company. The product reads a tender when the owner opens it, or ahead of
time when the verdict says Go or Consider (see "In the product" below).
`scripts/trial_requirement_reading.py` runs the same reader without writing
to the database.

## What the model sees

- **Pages.** The pages of the tender's documents that the document pipeline
  extracted (`document_pages`). A PDF over `DocumentPipelineConfig.max_pages`
  (200) is stored without text, so its terms cannot be read.
- **Selection.** The first two pages of each document come first, then the
  pages that score highest on the words of the selection section (suitability,
  financial capacity, technical capacity, standards, guarantees). Tables of
  contents score zero: they list every heading but hold no terms. The page
  after a chosen page comes too when it scores itself, or when a term sits in
  the last 800 characters of the chosen page. The budget is 80,000 characters,
  about 30,000 tokens.
- **Company facts.** The company's ΓΕΜΗ record (name, legal form, status,
  registration date, city, current ΚΑΔ) and up to 20 of its recent public
  contracts, plus the certificates the workspace entered in its certificate
  register (`tenant_certificates`) that are valid today. They say outright
  that turnover, staff and insurance are unknown, and certificates too when
  none were entered. Facts about people are not sent.

## What comes back

Key facts: deadline, award criterion, lots, joint bids, and two fixed fields
the model must fill, the participation guarantee and the minimum turnover
(null only when the notice does not ask for them). The trial showed that
asking for them as terms alone let the model miss one now and then.

For each term: kind (registration, turnover, experience, certificate, staff,
guarantee, insurance, other), the term in one sentence, the threshold, the
page, a quote, and the company's status with a reason.

The code then checks each answer:

- **Quote check.** The quote is looked up on its page, and on the next page
  when that was read too. Accents, case, punctuation and line breaks are
  ignored. The result is:
  - EXACT when the quote is found, or when every piece of a quote shortened
    with "..." is found;
  - CLOSE when 80% of its words are found;
  - MISSING otherwise.
- **Status.** "Not met" stands only for registration. The facts hold no
  turnover, certificates, staff or private work, and only recent public
  contracts, so an absent project means "confirm", not "fails".

Requests use the Responses API with strict JSON schema output and
`store: false`. A 429 or 5xx answer is retried after 2 s and 6 s, or after the
server's Retry-After, up to 30 s.

## Trial of 19 December 2026

The trial covered 20 open IT tenders (CPV 72/48) for the ITML workspace, with
`gpt-5.4-mini` at reasoning effort "low". Price: $0.75 per million input
tokens and $4.50 per million output tokens.

| Run | Change | Cost per tender | Terms | Quote EXACT / CLOSE / MISSING |
|---|---|---|---|---|
| 1 | first version, 60,000 characters | $0.024 | 184 | 107 / 74 / 3 |
| 2 | contents pages skipped, 80,000 characters | $0.028 | 170 | 85 / 78 / 7 |
| 3 | continuous quotes, one line per certificate, "not met" rule, quote pieces | $0.030 | 189 | 182 / 6 / 1 |

Each tender took 2 to 20 seconds.

**Recall.** The documents of all 20 tenders were searched for turnover, ISO
certificates, guarantees and insurance. Run 3 found:

- turnover in 12 of 12 tenders;
- certificates in 16 of 16;
- participation guarantees in 14 of 15.

The guarantee it missed was found in runs 1 and 2 from the same page, so the
model varies between runs. A fixed field for the participation guarantee and
turnover, like the deadline, would stop that. Run 1 missed one turnover term
because two contents pages had used the budget.

**Limits seen.**

- Two tenders had only a 6-9 page summary in ΚΗΜΔΗΣ: the full notice is on
  ΕΣΗΔΗΣ, so no terms can be read.
- Two notices of over 200 pages were stored without text.
- The model groups items differently between runs: one line for a team of 12,
  or one per role.

## In the product

**When a tender is read.**

- *Opened.* Opening a tender page calls `POST /v1/requirement-readings/{id}`
  when the tender has documents or a ΚΗΜΔΗΣ notice. The reading is queued as
  OPENED and goes ahead of read-ahead work. A short invitation takes about
  15 seconds.
- *Read ahead.* Every 10 minutes, when the worker is idle, it queues tenders
  whose stored verdict is Go, Go with a partner or Consider, whose deadline is
  more than 3 days away, and which have not been read. Only workspaces with a
  company ΑΦΜ in their profile take part. The limit is 40 a day per workspace
  (`PROCINTEL_REQUIREMENT_READINGS_PER_DAY`), counted by the Greek day.
- *Again.* A tender is read once. It is read again only when its documents
  change (page counts per document, `documents_key`), when the last reading
  failed, or when it had no documents and either documents arrived or 12
  hours passed. A reading stuck in RUNNING for 15 minutes is taken again;
  after 3 attempts it is FAILED.

**Where it is stored.** `tender_requirement_readings`, one row per workspace
and tender (migration 72, row security by workspace). Status is QUEUED,
RUNNING, READ, NO_DOCUMENTS, NO_MODEL or FAILED. The row keeps the model,
tokens, pages read and the full result.

**The worker.** `services/intelligence/requirement_jobs.py` runs beside the
durable job worker (`run_reading_worker` in `services/workers/durable.py`),
one reading at a time. For each reading it:

1. downloads up to 4 ΚΗΜΔΗΣ notices of the tender (20 downloads a minute at
   most) through the document pipeline;
2. loads the company facts and certificates;
3. reads, and stores the result.

When no model is configured it does nothing. The worker needs
`DOCUMENT_STORE_ROOT`, the document volume, the `PROCINTEL_LLM_*` settings
and, in production, `CLAMD_HOST` for the virus scan of downloads. Both
compose files set these.

**What uses it.**

- *The tender page.* The panel "Μπορώ να συμμετέχω;"
  (`apps/web/src/components/requirement-reading.tsx`) shows the key facts and
  the terms by kind. Each term has its status, threshold, reason and the
  quote with its page. A quote the code could not find on the page is
  marked. When the reading finishes, the verdict above it refreshes.
- *The verdict.* `load_requirements` uses the bid checklist first, then the
  reading, then the rule-based fields. Read terms become checklist items:
  - a term the company facts prove (a valid certificate, the ΓΕΜΗ
    registration) counts as met;
  - every other term is to be confirmed. The model's "not met" never rules
    the company out on its own.
  The verdict then names the terms to confirm, turnover and certificates
  first. The guarantee is left out: it is a cost, not a capability.
- *The bid checklist.* "Εξαγωγή απαιτήσεων από τα έγγραφα" in the bid
  workspace fills the checklist from the reading when there is one, and from
  the rule-based extractor otherwise.

**First day live (19 December 2026).** Read ahead for ITML: 35 tenders, all
READ, 726,737 input and 49,240 output tokens, about $0.77 in all, about
$0.02 a tender. Small invitations of 2 to 13 pages gave 0 or 1 term; one
14-page notice gave none, most likely because it is a summary. The opened
tender gave 2 terms, one of them a clause that only the software's creator
and rights holder may bid.
