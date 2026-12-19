# Reading a tender's participation terms ("Can I bid?")

`services/intelligence/requirement_reader.py` reads the participation terms of
one tender with the AI model and compares them with what is known about the
company. Trial only: `scripts/trial_requirement_reading.py` prints JSON lines
and writes nothing to the database.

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
  contracts. They say outright that turnover, certificates, staff and
  insurance are unknown. Facts about people are not sent.

## What comes back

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
