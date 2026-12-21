# Does the buyer pay, and what changed

Two answers on the tender page, added 20 Dec 2026. Both state what the
sources record and how sure that is. Neither guesses a cause.

## "Αξίζει ο φορέας;": payments and contracts that finish

Code: `services/analytics/payment_record.py`. Country figures: measured again
every week by the nightly cycle (`measure_country`, about 4 minutes, read-only)
and stored in `analytics_calibrations` ([measured-figures.md](measured-figures.md));
by hand `scripts/measure_payment_record.py --write`. The shipped
`payment_record_calibration.json` is used only until the first measurement.

What the data allows:

- ΚΗΜΔΗΣ payment records became common in January 2026 (about 50,000 a month
  since then, under 10,000 a month before). Payments are measured only on
  contracts signed from 1 Jan 2026. Contract changes and terminations are
  complete from 1 Jul 2025.
- Links between payments and contracts are incomplete. In a sample of 300
  payments that sit apart from any contract (Sept 2026), 95% named no contract
  in the source at all, so no official reference can attach them. The
  references linker attaches the other 5%.

Each payment figure is therefore a range:

| end | counts a contract as paid when |
|---|---|
| low | a payment the source links to it falls in the window |
| high | ... or an unlinked payment from the same buyer to the same supplier does |

Figures:

- First payment within 90 days of signing, for contracts signed at least 120
  days ago (a 30-day publication lag is allowed).
- Paid in full (at least 90% of the latest value, after amendments) for
  contracts that ended at least 3 months ago.
- Amendments: how many contracts were amended, extended or raised in value.
- «Λύση Σύμβασης»: contracts the source marks as ended early. Cancellations
  «λόγω λανθασμένης καταχώρησης» are data corrections and are left out
  everywhere.

Country, 20 Dec 2026 (2,865 buyers): paid within 90 days 30–53% (166,390
contracts); paid in full 45–56% (63,935); amended 4.3% of 416,175 since July
2025; «Λύση Σύμβασης» 0.34%.

The tone is set only by clear differences:

- WARN when the buyer's best case is below the country's worst case, or when
  at least 2 contracts and at least 2% of them were ended early.
- GOOD when the buyer's worst case is above the country's best case.
- A range wider than 40 points says nothing. It is shown as "δεν φαίνεται
  καθαρά" and never sets the tone.

Measuring the largest buyers takes 5–10 s. Each buyer's record is kept once a
day in `buyer_payment_records` (migration 75) and shared by the API and the
workers. Recalibrate the country figures when payment history grows (monthly
is enough).

## "Τι άλλαξε;": what changed and what happened around it

Code: `services/product/what_changed.py`. API:
`GET /v1/processes/{id}/changes`. Page: the «Τι άλλαξε» tab on a tender.

On the tender:

- Its acts in order.
- Amendments, from AMENDS links. Most amendments share their date with the act
  they change, so the order comes from the links, not the dates. A deadline
  change is compared by calendar day in Greece. A budget of 0 means the record
  left it out.
- Cancellations, quoting the source's own type and reason word for word.
- Contract changes (value, end date).
- Payments as a total and as a share of the contract value.

Around it:

- Similar purchases by the same buyer within 3 years: same CPV group and
  title similarity of at least 0.3. Checked on ITML's open tenders: above 0.3
  they were the same kind of work, below it mostly unrelated.
- Press articles naming the buyer or the winner.
- ΓΕΜΗ status changes of the winners.

These are shown next to the tender's events, never as causes. A unit test
fails if any sentence uses causal words.
