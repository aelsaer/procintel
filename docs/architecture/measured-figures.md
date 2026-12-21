# Measured figures: where every number comes from, and when it is renewed

Added 20 Dec 2026. Every figure the tool shows is either computed when the
page asks for it, renewed by the nightly cycle, or a stated assumption the
owner can change. None depends on a script someone has to remember to run.

## The measured sets

Five sets of figures are measured on the loaded history, not typed in. Each is
measured again by the nightly cycle (02:30 Athens, `services/analytics/recalibrate.py`,
after the marts and delivery, before web intelligence) when it is due, on a
period computed from the data: the last award loaded and the first month of
the unbroken run of well-covered months before it.

| Set | Used by | Every | Period measured |
|---|---|---|---|
| `odds` | "Μπορώ να κερδίσω;", cost of an offer per win | 28 days | up to 2,500 tenders and 2,500 direct awards from the last 6 months, each with 12+ months of history before it |
| `coming_up` | the "Τι έρχεται" list | 7 days | contracts signed in the 137 days that end 395 days before the last award |
| `direct_award` | direct awards coming, the request answer | 7 days | requests in the 90 days that end 120 days before the last award |
| `repeat_purchase` | the current-supplier warning | 7 days | requests in the 45 days that end 120 days before the last award, a year or more after the history starts |
| `payment_record` | the country comparison in "Αξίζει ο φορέας;" | 7 days | every buyer's contracts since July 2025 and payments since January 2026, as of the day |

Each measurement is a row of `analytics_calibrations` (migration 76) with its
period and time; older rows stay, so a change in a figure can be traced. Every
process (API, job worker, maintenance, scheduler) reads the latest row per set
when it answers (`calibrations.refresh_if_stale`, at most every 10 minutes,
inside a savepoint so a failed read never spoils the request). The JSON file
next to each module is used only until the first row exists.

Guards:

- A measurement whose sample is under half the last one's is not stored: that
  is a gap in the loaded data, not a change in the market. The last one stays
  and the log says why. For the odds the comparison is per procedures group.
- A set without enough history for its period is skipped with the reason.
- One failing set does not stop the others, and the cycle goes on.

`odds` also stores how the verdict itself did on the same sample: how often a
company new to the buyer won where the answer was Go, Consider or Skip, and
how often the company named by the "same winner" rule won again.

Visible in the tool: the help page (`/help#figures`, API `GET /v1/help/figures`)
lists each set with what it is used for, the period, the date measured, the
next measurement, the sample and its main numbers. The tender verdict card
links to it.

Due dates count calendar days in Athens time, so a measurement made on the
20th, by hand in the evening or at night, is due again on the night of the 27th.
The first full run on the live data took 96 minutes, 70 of them for the odds.

By hand: `python -m services.analytics.recalibrate [--force] [--only NAME]`, or
the scripts `scripts/backtest_*.py` and `scripts/measure_payment_record.py`
for another period (`--write` / `--calibrate` store into the same table).
`run-once` and `run-daily` take `--no-recalibration`.

## Everything else

| Figure | How it is kept current |
|---|---|
| Verdict and its seven answers | computed when the tender page opens; stored nightly for the lists (`tender_verdicts`) |
| Bid signals: incumbent and streak, newcomer shares, buyer's payment delay, price discount and budget-copied awards, competitors, deadlines (W-, B-, P-, T- codes) | computed on request from `process_rollups`, which the nightly marts refresh |
| Cost of an offer and what a win leaves | computed per tender on request; the company's margin from its filed accounts, read by the nightly web step (`financials`, below) |
| A buyer's payment record (ranges, amendments, terminations) | computed on request, kept for the day in `buyer_payment_records` |
| What changed, and around the tender | computed on request |
| Market page (discounts, leaders, concentration, successions) and unit prices | computed on request |
| Coming up and direct-award lists | computed on request (kept an hour per profile) with the measured sets above |
| Opportunity scores, marts, pre-tender signals, search index | nightly |
| Company websites, media, ΓΕΜΗ filings | nightly web step |
| Own company's turnover and profit | nightly web step: statements not read yet are read; the ΓΕΜΗ filings are listed again while last year's statement is missing (`--refresh-when-due`) |

Stated assumptions, not measurements (`services/product/bid_cost.py`, editable
in the profile): the cost of a working day, the days an offer takes by
procedure and size, the bank guarantee fee, and the margin used when no
accounts were read. The verdict's thresholds (8% and 20% newcomer odds, and
the like) are policy, set in `services/product/verdict.py`.

## One-time work that is not repeated

- Mistyped ΑΦΜ merges (19–20 Dec): done for the reviewed list. Acts loaded
  later that name one of those mistyped numbers resolve to the right company
  automatically (`AFM_ALIAS`). New mistypes are not merged without review:
  `scripts/fix_mistyped_afm.py PLAN.csv --sweep` lists and applies them by hand.
- Investigations that shaped the design (end dates do not predict re-tenders;
  ΚΗΜΔΗΣ payments common only from January 2026; most unlinked payments name no
  contract) are written in the design notes. The tool does not show them as
  figures; what it shows per tender or buyer is computed as above.
