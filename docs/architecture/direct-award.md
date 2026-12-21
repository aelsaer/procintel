# Before the direct award

Most public contracts in Greece are direct awards: 77% of contracts signed since
July 2025, typically about 6,000 euros. Before buying, the buyer publishes its
request for funds (αίτημα). The home page lists recent requests in the
workspace's field and region that will most likely be given without a tender,
so the company can ask the buyer to send it the invitation in time.

| Part | Where |
|---|---|
| Bands, list, cache | `services/analytics/direct_award.py`; figures in `analytics_calibrations` ([measured-figures.md](measured-figures.md)) |
| Repeats and call-offs | `services/analytics/repeat_purchase.py`; figures in `analytics_calibrations` |
| Measurement | `services/analytics/backtests/`, weekly in the nightly cycle; by hand `scripts/backtest_direct_award.py`, `scripts/backtest_repeat_purchase.py` |
| Verdict rule | `LIKELY_DIRECT_AWARD` in `services/product/verdict.py` |
| API | `GET /v1/intelligence/direct-award-watch` |
| Screen | "Πριν την απευθείας ανάθεση" on the home page (`DirectAwardSection`) |

## What happens after a request

Requests published 1 April to 30 June 2026, followed for 120 days (measured
19 December 2026). "Signed" means a contract in the same process.

| Net amount | Signed | Direct award, of signed | No invitation, of direct | Days to contract (middle half) | Days to invitation (median) | New supplier: with / without invitation |
|---|---|---|---|---|---|---|
| 2,500–5,000 | 9,748 | 92% | 31% | 0–31 | 4 | 40% / 8% |
| 5,000–10,000 | 8,814 | 91% | 17% | 9–36 | 4 | 41% / 14% |
| 10,000–20,000 | 7,849 | 91% | 12% | 11–38 | 5 | 43% / 23% |
| 20,000–30,000 | 5,982 | 90% | 6% | 14–42 | 6 | 45% / 31% |
| 30,000–60,000 | 2,641 | 86% | 9% | 14–47 | 6 | 48% / 30% |
| 60,000–140,000 | 853 | 49% | 43% | 13–57 | 12 | 50% / 33% |
| over 140,000 | 938 | 47% | 58% | 12–42 | 9 | 39% / 37% |

"New supplier" means no contract or award with that buyer since July 2025.

What this says:

- Up to 60,000 euros net, a signed request is a direct award nine times in ten.
  Above that, half; those requests stay "not announced yet" in the verdict.
- Most direct awards do follow a published invitation, a few days after the
  request. Being invited matters: suppliers new to the buyer got 40–48% of
  invited awards and 8–30% of the others.
- So the request is the first public sign, usually a few days before the
  invitation, and for the uninvited share the only one before the contract.

A band is used only when at least 80% of its signed requests were direct awards
and at least 500 were signed (`MIN_DIRECT_PCT`, `MIN_SIGNED`).

## The list

- Requests the workspace's last scoring run matched (the radar's own set, so
  field and region match exactly as there), checked again against the profile.
- Its amount falls in a direct-award band; nothing else is published in the
  process yet (no invitation, award or contract).
- Published within the band's usual signing window (the 75th percentile of days
  to contract); a request older than that drops off.
- Beside each: the buyer's direct awards in the same CPV group (first three
  digits) over the last year, how many suppliers got them and who got most
  ("εσάς" when that is the workspace's own company).
- Call-offs under a framework agreement are left out: only the agreement's
  members can get them.
- A request that repeats a contract the buyer signed in the 400 days before
  names that contract's supplier and date. Order: the company's own repeats
  first, then requests that repeat nothing (or repeat in a division where
  newcomers still got 20% or more of repeats), then repeats that most likely
  stay with the earlier supplier; by signing window within each. The
  measurement is in [verdict.md](verdict.md#repeats-and-call-offs).

Reading the radar's matches takes under a second; matching all 112,000 requests
of 47 days again took 9–13 seconds during the history load. The cost: while the
score trigger is off (bulk loads), the list is as old as the last scoring run.
Results are cached for an hour per profile.

## Recalibrating

The nightly cycle measures both again every week: requests in the 90 days (45
for repeats, which also need a year of contracts before them) that end 120 days
before the last award loaded. By hand, for another period (`--write` stores it
in `analytics_calibrations`):

    DATABASE_URL=postgresql://... python scripts/backtest_direct_award.py \
        --since 2026-04-01 --until 2026-06-30 --write

The period must end 120 days before the last contract loaded. `--history-from`
is the first month of contracts loaded (default July 2025); a longer history
makes "new supplier" stricter and the new-supplier shares lower.

Repeats, with requests that have at least a year of contracts before them:

    DATABASE_URL=postgresql://... python scripts/backtest_repeat_purchase.py \
        --since 2026-07-01 --until 2026-08-15 --write

`--similar-from 0.5 --similar-from 0.7` prints the numbers at other overlap
cut-offs without writing them.

## Limits

- About 40% of requests up to 30,000 euros (57% for 30,000–60,000) had no
  linked contract within 120 days: the buyer did not proceed, or the link is
  missing. The shares above are of signed requests.
- Requests carry no procedure; the amount is the only clue.
- Buyer contact details are almost never in the data (25 of 1,407 buyers), so
  the row shows the buyer and the request, not a person to call.
