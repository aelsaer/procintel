# Source contract: TED Search API

Spec refs: `description.txt` §3.8, §21.

## Role

European-level publication and comparison (P2): identifying Greek contracts
published EU-wide, cross-country comparison, European buyer/supplier
analysis, CPV market sizing, value/procedure comparison, eForms enrichment.

## Access

TED Search API v3. Search endpoint, bulk XML download. **No authentication
required** for the Search API.

## Version-aware parsing — mandatory

Do not attempt a single parser without version awareness:

```
TED parser
  ├── legacy forms
  ├── eForms version A
  ├── eForms version B
  └── unknown-version quarantine
```

Every normalized field must record `source_path`, `parser_version`, and
`confidence` (`ted_notice_details` + `field_provenance`).

## Fields captured

Raw XML/JSON, TED notice ID, publication number, eForms version, notice type,
buyer, supplier, CPV, lots, estimated/awarded value, procedure, dates,
country + NUTS, related notices.

Framework classification requests `framework-agreement-lot` and
`framework-agreement-part` (BT-765), plus `contract-framework-agreement`
(BT-768), using the [official search field names](https://docs.ted.europa.eu/ODS/latest/reuse/field-list.html).
The [BT-765 codes](https://docs.ted.europa.eu/eforms/1.12/reference/code-lists/framework-agreement.html)
`fa-mix`, `fa-w-rc`, and `fa-wo-rc` identify framework agreements; `none`
does not. BT-768 `true` identifies a call-off and takes precedence over
framework-parent evidence, consistent with the
[TED clarification](https://op.europa.eu/en/web/ted-eforms/minutes_q2_20_june_2024).
Retained payloads without these fields need to be fetched again to recover
structured classification; parser version `ted-normalize-v3` records this change.

## Linkage to ΚΗΜΔΗΣ (§21.3), in order

1. Exact TED notice ID.
2. Explicit reference in a document.
3. Buyer VAT + publication date + CPV.
4. Buyer name + title + amount + date.
5. Manual review.
