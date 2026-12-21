# What is coming next

The home page lists contracts in the workspace's field and region that the
buyer may sign again in the next three months, each with when, last year's
supplier and value, and how often such contracts were in fact signed again.

| Part | Where |
|---|---|
| Rules and query | `services/analytics/coming_up.py` |
| Measured rates | the latest `coming_up` row of `analytics_calibrations` ([measured-figures.md](measured-figures.md)); `coming_up_calibration.json` until the first one |
| Measurement | `services/analytics/backtests/coming_up.py`, weekly in the nightly cycle; by hand `scripts/backtest_coming_up.py` |
| API | `GET /v1/intelligence/coming-up` (`horizon_days`, `limit`) |
| Screen | "Τι έρχεται" on the home page, `ComingUpSection` in `apps/web/src/app/page.tsx` |

## What the data supports

Checked on 18 Dec 2026 against contracts signed July 2025 – December 2026.

**A contract's end date does not say when the buyer buys again.** For 3,000
contracts that ended April–June 2026, the same buyer signed something in the
same CPV class (first four digits) within 60 days of the end date about as often
as in a 120-day window that had nothing to do with it (works 77% against 78%,
supplies 72% against 70%, services 71% against 66%). Buyers buy the same kind of
thing all year. The older renewal list (`renewal_signals`, "λήγει σε N ημέρες")
rests on the end date and should not be read as a forecast.

**One-year service contracts come back around their anniversary.** For every
contract signed 1 July – 15 November 2025, the script asks whether the same buyer
signed another contract in the same CPV class at half to double the value in
three windows of about two months: around the anniversary (335–395 days later),
the two months before it (275–334) and half a year later (150–210).

| Contracts | Number | Around the anniversary | Two months before | Half a year later | Same supplier again |
|---|---|---|---|---|---|
| Services, one-year term | 7,780 | **44.1%** | 20.6% | 16.9% | 65.2% |
| Services, shorter term | 28,739 | 35–44% | 30–37% | 26–31% | 38–40% |
| Supplies, one-year term | 6,203 | 51.4% | 47.7% | 43.3% | 32.9% |
| Supplies, no end date | 24,509 | 81.9% | 81.3% | 80.5% | 68.6% |
| Works | 4,099 | 37–40% | 30–37% | 30–35% | 12–19% |

A group is listed only when its anniversary rate is at least 1.5 times both
comparison rates, over at least 500 contracts. Today that is one group: services
with a term of 300–425 days. Longer contracts are left out, both here and in the
measurement, because they are not bought again after a year.

## The list

- Contracts signed 335–395 days before a date in the next 90 days, in the
  profile's field and region by the same matching as the opportunity list
  (`rule_matches`, including the main-code rule for records that span many
  CPV divisions).
- Left out when the same buyer has already signed a contract in the same class
  at half to double the value since day 275.
- Linked to the buyer's new call for bids when it has already published one in
  the same class since day 275.
- The answer for one profile is kept for an hour.

Each row says what was signed last year, when and with whom, and the window when
it may be signed again. The note under the list gives the measured rates. It is
an estimate, not a promise: the right moment to talk to the buyer.

## Recalibrating

The nightly cycle measures again every week, on the contracts signed in the 137
days that end 395 days before the last award loaded. By hand, for another period:

    python scripts/backtest_coming_up.py --since 2025-07-01 --until 2025-11-15 --write

`--write` stores it in `analytics_calibrations`; the anchor period must end 395
days before the last contract loaded.
