# Design decisions, limits and scaling

## Decisions (and what I traded away)
| Decision | Why | Trade-off |
|---|---|---|
| Money as integer paise | Totals reconcile exactly; no float drift | Conversion at the API edge |
| Transactional outbox for webhooks | The invoice and its event commit together, so a crash cannot lose or invent events | Needs a worker (`scripts/dispatcher.py`); delivery is at-least-once |
| Deterministic Idempotency-Key (`event:entity_id`) | Retries and replays are safe for the receiver | Receiver must dedupe on the key |
| HMAC with constant-time compare, checked before parsing | Forged payment webhooks are rejected before any business logic runs | No timestamp in the signature yet, so a captured valid request could be replayed; idempotency on `external_ref` limits the damage |
| 4xx fail fast, 5xx/408/429 retry with backoff | Retrying a bad secret never helps and hides the root cause | Slow receiver can exhaust 5 attempts, so dead letters + replay exist |
| Migration blocks on unconfirmed mappings | A silently wrong column mapping is the most expensive failure | A human step on every new export format |
| Reconciliation re-reads the database | Control totals must not rely on the ETL's own counters | One extra query |
| Write lock before the credit check (`BEGIN IMMEDIATE`) | Found in review: concurrent approvals could both pass and exceed the limit | Writers serialise on SQLite; on PostgreSQL use `SELECT ... FOR UPDATE` on the customer row |

## Known limits (deliberate for v1)
- **SQLite is single-writer.** Fine for one customer's order volume; move to PostgreSQL for concurrent write load.
- **API keys are stored in plaintext and seeded demo users exist.** Production needs hashed keys or an identity provider; `ERP_ENV=production` refuses demo values.
- **No TLS, rate limiting or request-size limits** in the app; those belong at the reverse proxy.
- **`init_db` runs on every request** (cheap idempotent DDL); initialise once at startup for production.
- **Order status has no `partially_paid` state**; the payment response does (see `platform_gaps.md` #8).
- **Payment terms are a constant (30 days).** Should be per-customer configuration.

## Scaling: measured, not assumed
`python scripts/perf_check.py --orders N` builds a throwaway database and times every report (Python 3.12, SQLite, one core):

| Invoiced orders | ar_ageing | dso | revenue_by_month | top_customers |
|---|---|---|---|---|
| 50,000 | 49 ms | 27 ms | 24 ms | 56 ms |
| 500,000 | 545 ms | 323 ms | 253 ms | 1,464 ms |

Reports scale roughly linearly with history (10x data ≈ 10-25x time). `ar_ageing` uses indexes; the other three scan the
invoice history by design. Next steps if a customer outgrows this: limit reports to a rolling window, keep a nightly summary
table, then move to PostgreSQL with partitioning by invoice month.

## DSO of about 144 days: why, and what I would check on real data
DSO here is open AR ÷ revenue invoiced in the last 90 days × 90. The synthetic data has many old invoices that never received a
payment (45% of open AR is 90+ days past due), so the ratio is high against 30-day terms. On a real customer I would check, in this order:
(1) payments in the legacy export not matched to invoices, (2) credit notes and returns not migrated, (3) disputed invoices,
(4) genuinely slow payers. Only then would I tell finance the number is a collections problem.
