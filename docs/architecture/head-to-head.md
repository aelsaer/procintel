# Who beats whom: bidder lists in award decisions

"X beat Y" needs two facts about one tender: both made an offer, and only X
won. ΚΗΜΔΗΣ publishes the winner but not the other bidders. Their names are in
the text of the award decision, so they are read from there.

Code: `services/documents/bidders.py` (reads the text),
`services/competitors/bidder_lists.py` (decides which lists belong to the tender
and who the companies are), `services/competitors/bidder_scan.py` (the job),
`services/analytics/head_to_head.py` (the answers). API:
`GET /v1/companies/{id}/head-to-head` and
`GET /v1/markets/cpv/{prefix}/head-to-head`. Backlog: AI-01, W-07, W-08.

A wrong "X lost to Y" is worse than a missing one, so every rule below prefers
to leave something out.

## 1. Reading the bidders

Rules only, no AI model. A company counts as a bidder when the decision names it:

- in a numbered list or table after wording such as "υπέβαλαν προσφορά οι
  εξής" or the header "Οικονομικός Φορέας / Α/Α Υποβολής";
- in a list exactly as long as the stated number of offers ("τρεις (3)
  προσφορές: …"). The count vouches for names without a legal form;
- in a sentence that says its offer was rejected.

Committee members, invited companies, and lists of documents are left out.

## 2. Is it this tender, and who is the company?

- **The official winner must be in the same list.** Decisions quote other
  tenders, and one board decision can approve many unrelated purchases.
- **Linking to a company** is by ΑΦΜ, or by exact name ignoring legal form,
  accents and Greek/Latin look-alikes. The name must belong to one company.
  Records created by a mistyped ΑΦΜ are ignored when one company clearly
  stands out: it has a ΓΕΜΗ record and at least ten times the acts.
- A name that cannot be linked is stored as a bidder, but never shown as having
  lost to someone.

## 3. What counts as a win

Only tenders with **one** winner count as won or lost. Tenders with several
winners count as "met". Three things make a tender one with several winners:

- several official winners on the award;
- several awards with the same bidder list from the same buyer. ΚΗΜΔΗΣ records
  each lot as its own award (`list_key`: names plus offer numbers);
- the decision's own text awards something to another listed bidder. ΚΗΜΔΗΣ
  sometimes records only one of the winners.

A win rate is shown from 5 single-winner tenders up.

## 4. Quality, measured 16 December 2026

On 7,017 award decisions from the live database:

- 58 tenders give at least one losing bidder; 26 of them have one winner and
  yield 23 winner–loser pairs;
- all single-winner pairs were read against the source. That check found three
  tenders where a "loser" had won items too, which led to the last rule in
  section 3;
- on 299 documents set aside before the rules were written, 21 of 22 losing
  bidders were right. The wrong one was a winner under its trade name, and was
  not linked to a company.

**Recall is modest.** Of 85 decisions that state several offers and have a
recorded winner, 25 give a losing bidder. The rest mostly name sole traders
without an ΑΦΜ, use layouts the rules do not read, or had only winners.

## 5. Running it

The daily cycle scans new decisions right after the winner facts
(`DAILY_BIDDER_SCAN_DOCUMENTS`, default 20,000). By hand:
`python -m services.competitors.bidder_scan --limit 5000`.

`document_bidder_scans` (migration 66) remembers what was read. Raising
`EXTRACTOR_VERSION` makes the next run read everything again. Acts not linked to
a tender yet wait.

## 6. Limits

- It can only know tenders whose decision was downloaded and lists its bidders.
  Most awards are direct, with one company.
- Offer prices are not stored. A first version matched a price to the wrong
  company, so prices were taken out.
- A lot whose award has not been published yet can make a tender look like it
  had one winner until the next award arrives.

## 7. Tests

`tests/unit/test_bidder_lists.py`, `tests/integration/test_head_to_head_db.py`
(repeatable on one database) and `apps/web/e2e/head-to-head.spec.ts`.
