# Platform feature activation

Migrations 58–62 add framework-watch delivery, billing receipts, source-linked lots
and unit prices, native CRM connections, document chunks and support conversations.
Apply them through `./db/run_migrations.sh` before starting the updated API or workers.
No production migration or provider configuration is performed by the implementation.

## Scheduled work

Both development and production Compose include `platform-maintenance`, running
every five minutes. Production waits for successful migrations and uses the
restricted `procintel_app` database role. It loads the same `.env.production` as
the API, including SMTP, CRM encryption and optional embedding configuration.
`PLATFORM_MAINTENANCE_INTERVAL_SECONDS` (default 300) and
`PLATFORM_MAINTENANCE_BATCH_SIZE` (default 100, range 1–1000) control its cadence
and bounded CRM/embedding work. Outside
Docker, schedule `python -m services.product.maintenance run-once`, or run
`python -m services.product.maintenance run-forever --interval 300` under a supervisor.
It handles framework expiry, daily alert digests, CRM polling, embedding batches and
support SLA escalation. Provider failures are isolated and reported in worker logs.

Framework watches create an inbox event once per expiry date and notice period.
Changing the expiry produces a new event. Unknown and expired dates are excluded.
Email is opt-in when creating the watch and uses the existing daily digest schedule
and retry mechanism. Configure `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`,
`SMTP_PASSWORD`, `SMTP_FROM_ADDRESS` and `SMTP_USE_TLS` on the maintenance worker.
Removing the watch deactivates its alert rule while retaining inbox history.

## Billing

Set `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, `PROCINTEL_WEB_ORIGIN` and the
`STRIPE_PRICE_<PLAN>_<MONTHLY|ANNUAL>` price IDs on the API. Enable plan changes,
cancellation, invoice history and payment-method updates in the Stripe customer
portal, using the same configured product prices.

For the bundled web proxy, register
`https://<PROCINTEL_HOSTNAME>/api/v1/commercial/webhooks/stripe`. The direct API
path is `/v1/commercial/webhooks/stripe`; the public hostname routes API requests
through `/api/`. Production sets `PROCINTEL_WEB_ORIGIN` from its HTTPS hostname
for checkout and portal redirects.

Subscribe to `checkout.session.completed`,
`customer.subscription.created`, `.updated`, `.deleted`, `.paused`, `.resumed`,
`invoice.paid`, `invoice.payment_failed` and `invoice.payment_action_required`.
Signature validation, transactional event receipts and serialized retrieval of
current subscription state make duplicates and out-of-order notifications safe.
Plans follow provider price IDs, including changes made through the portal.
Failed or incomplete payments do not grant active entitlements. Settings offers a
portal session for an existing subscription instead of creating a second checkout.

See Stripe's [subscription webhook guide](https://docs.stripe.com/billing/subscriptions/webhooks)
and [customer portal setup](https://docs.stripe.com/customer-management/integrate-customer-portal).

## Lots and unit prices

KHMDHS ingestion preserves explicit lot identifiers and object-detail quantities.
TED nested lots and UBL/eForms XML preserve each lot's CPVs, values, currency and
suppliers. eForms winning suppliers are resolved through signed tender, tendering
party and organization references. Flattened Search API arrays cannot establish
these associations and are deliberately not zipped together. Group-level award
values are not allocated to individual lots.

Import official XML with:

```bash
python -m services.ingestion.connectors.ted.bulk --xml notices.xml --raw-root ./raw
```

This retains raw evidence and supports repeated imports. Lot process IDs follow
subsequent process assignment and merges. The process page shows lots and line items.
Comparisons require an exact normalized description, CPV, normalized unit, currency
and NET tax basis, and at least three other independent processes. They use one
latest eligible contract per process within the requested period. Unknown pack
sizes and quantities remain incomparable; prices are nominal, without inflation
or exchange-rate adjustments. These are source-based comparisons, not a claim that
products with different descriptions are equivalent.

See the official [eForms lot and tender structure](https://docs.ted.europa.eu/eforms/1.15/schema/all-in-one.html).

## CRM

Set a persistent Fernet key as `PROCINTEL_CRM_ENCRYPTION_KEY` on both API and
maintenance worker. Back up the key securely; changing it without re-encrypting
stored credentials requires reconnecting CRM accounts. Credentials are encrypted
in the database and are never returned by the connection API.

Workspace owners/admins configure connections in Settings. HubSpot supports a
private-app access token; OAuth credentials with a refresh token, client ID and
secret are also supported. Salesforce uses a tenant's HTTPS
`<domain>.my.salesforce.com` instance and OAuth credentials. Provision a **unique**
external-ID property on HubSpot deals or Salesforce opportunities and enter its
API name. Map ProcIntel statuses to distinct provider stage IDs/names; HubSpot
pipeline IDs are optional. Salesforce requires a close date; the submission due
date supplies it, or use the CRM close-date field in the bid workspace (API: `payload.close_date`).

Start synchronization from a bid workspace. Deal title, estimated amount and due
date flow outward; stage changes synchronize in both directions. Both sides
changing a stage produces a visible conflict with explicit “keep ProcIntel” and
“keep CRM” controls. Unknown stages fail visibly. Unique external IDs prevent
duplicate deals on retries. Polling runs every 15 minutes after success; failures
back off and become FAILED after eight attempts. Sending again retries a failed
record. Disconnecting stops synchronization and clears stored credentials.

Existing custom/Pipedrive webhooks remain available. Native adapters use
[HubSpot unique-property upserts](https://developers.hubspot.com/docs/api-reference/legacy/crm/using-object-apis)
and [Salesforce external-ID upserts](https://developer.salesforce.com/docs/platform/api-rest/guide/dome-upsert.html).

## Document retrieval and tables

Set `PROCINTEL_EMBEDDING_MODEL`, `PROCINTEL_EMBEDDING_API_KEY` and optionally
`PROCINTEL_EMBEDDING_ENDPOINT` on both API and maintenance worker. The default
endpoint is the [OpenAI embeddings API](https://developers.openai.com/api/reference/resources/embeddings/methods/create).
Enabling this sends document chunks and search queries to that configured provider.
Without configuration, indexed vectors, or during a provider outage, search uses
the existing lexical path. Citation labels show the retrieval method actually used.

Chunks retain page citations, and re-extraction invalidates old vectors. Semantic
and lexical ranks are combined within the requested process; no cross-process
search is performed. Vectors use PostgreSQL arrays, without requiring pgvector.
PDF coordinates and explicit text delimiters produce reviewable table candidates.
Header/row relationships feed requirement extraction and retrieval; scanned tables
without recoverable layout may still require manual review.

Backfill parsed line items, stored lot observations and document chunks in bounded batches:

```bash
python -m services.product.maintenance backfill --limit 500
```

Repeat until both counts are zero. JSON null/scalar fields and whitespace-only
pages are skipped. The version marker makes completed imports idempotent, and
unversioned partial line imports are rebuilt. Locked acts/pages are skipped until
the next batch; run a final pass after concurrent ingestion/backfill jobs finish.
Historical PDFs retain their existing extracted
text; coordinate-based table extraction requires PDF reprocessing. Previously
flattened TED records need official XML import to recover lot associations.

## Support

Set `PROCINTEL_SUPPORT_SUBJECTS` to a comma-separated allowlist of trusted OIDC
subject IDs on the API. Tenant OWNER/ADMIN roles alone do not confer cross-tenant
support privileges. Agents receive an open-ticket queue across workspaces, ticket
assignment, internal notes and customer replies. Customers can reply, resolve,
close, reopen and escalate their workspace's tickets. Internal notes are filtered
from customer responses. Version checks reject stale updates. Unanswered tickets
past their response SLA are escalated by the maintenance worker.
