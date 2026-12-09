# Requirements: Order-to-Cash for "Sahyadri Distributors" (fictional)

**Context.** A Pune FMCG distributor runs orders in spreadsheets and an old desktop system. Finance chases
payments by phone, nobody trusts the AR number, and invoices are typed by hand after an order ships.

**Problem behind the request.** The ask was "an invoicing screen". The actual pain is *cash*: invoices go out late,
customers exceed credit without anyone noticing, and payments aren't matched to invoices. So scope is the full
order → invoice → payment loop plus reporting, not just a screen.

**Out of scope (v1, agreed trade-offs):** GST/e-invoicing, partial shipments, returns/credit notes, multi-currency,
a UI (API + reports first; screens are a configuration step on the platform).

## User stories and acceptance criteria

### US-1 Create a sales order (Sales)
As a sales rep, I want to create an order for a customer so that it can be approved and billed.
- AC1: Given a valid customer and SKUs, when I submit lines with qty > 0, then a `draft` order is created and
  prices come from the product master (not typed by the rep).
- AC2: Unknown customer, unknown SKU, empty lines or qty ≤ 0 are rejected with 422 and a clear message.

### US-2 Approve with credit control (Finance)
As a finance user, I want approval to check the customer's credit so that we don't ship to customers who are over-limit.
- AC1: Approval is allowed only for `draft` orders; any other state returns 409.
- AC2: If open receivables + this order > credit limit, approval fails with 422 and the order stays `draft`.
- AC3: Only finance/admin can approve; sales gets 403.

### US-3 Automatic invoicing (System)
As finance, I want an invoice created the moment an order is approved so that billing is never late.
- AC1: On approval the order moves `approved → invoiced`, an invoice `INV-<order_no>` is created with 30-day terms.
- AC2: An `invoice.created` event is queued to the accounting system in the same transaction.

### US-4 Sync invoices to accounting (Integration)
As finance, I want invoices pushed to the accounting system reliably so that the books match the ERP.
- AC1: Requests are HMAC-SHA256 signed and carry an `Idempotency-Key`; the receiver ignores duplicates.
- AC2: Network errors / 5xx / 429 are retried with exponential backoff; non-retryable 4xx are not.
- AC2b: Signed requests carry `X-Timestamp`; the signature covers `timestamp.body`; requests more than 300 s from server time are rejected as stale.
- AC3: After the max attempts the event goes to a dead-letter table with the error, and can be replayed after the fix.

### US-5 Record payments from the gateway (Integration)
As finance, I want gateway payment notifications applied automatically so that invoices close without manual matching.
- AC1: Requests without a valid signature are rejected (401) and nothing is written.
- AC2: The same notification twice (same `external_ref`) is recorded once.
- AC3: When payments equal the invoice amount the order becomes `paid`; overpayment is rejected (422).

### US-6 Migrate legacy data with proof (Implementation)
As the customer's finance head, I want proof that migrated numbers match the old system before go-live.
- AC1: Every legacy order row is either loaded or rejected with a reason; nothing silently disappears.
- AC2: Legacy header total = migrated total + rejected total, to the paisa; migrated total is re-read from the DB.
- AC3: A reconciliation report lists rejected rows so the customer can fix them at source.

### US-7 Receivables reporting (Finance)
As a finance manager, I want AR ageing, monthly revenue vs collections, top customers and DSO.
- AC1: Reports are plain SQL files that can be reviewed and reused; finance/admin only.
- AC2: AR ageing total equals open AR in the DSO report (tested).

### US-8 Roles and permissions (Admin)
- AC1: admin = master data + everything; sales = create/cancel orders; finance = approve, payments, reports.
- AC2: Missing/invalid API key → 401; wrong role → 403; every state change is written to `audit_log`.

### US-9 Map unfamiliar legacy columns safely (Implementation)
As an implementation engineer, I want a proposed field mapping with confidence scores so that onboarding a new export is fast and wrong mappings are caught.
- AC1: Every legacy column gets a proposed target field, a confidence score and its detected value type.
- AC2: Columns below the 0.65 threshold are flagged `needs_review`; the migration refuses to run until each is confirmed in `config/mapping_overrides.json`.
- AC3: The mapper runs offline and deterministically; the optional LLM hook is skipped without a key and never changes a mapping on its own.

### US-10 Operate it (Support)
- AC1: `/health` reports `degraded` when dead letters exist; `/metrics` reports webhook, order, AR and last-migration figures.
- AC2: `docs/runbook.md` gives symptom, root cause and fix for three incidents, each covered by an automated test.
