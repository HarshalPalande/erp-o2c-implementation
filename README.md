# ERP Order-to-Cash Implementation

An end-to-end **Order-to-Cash (O2C)** implementation for a fictional FMCG distributor in Pune, built the way an
implementation engineer would deliver it to a customer: data model, workflow automation, roles and permissions,
integrations, legacy data migration with reconciliation, data-quality gates, reports, tests and a deployment checklist.

**One command runs everything:** `./run_all.sh` (generate legacy data → migrate + reconcile → data-quality checks →
end-to-end workflow walkthrough → tests → reports). It exits non-zero if any step fails.

![Dashboard](reports/dashboard.png)

## The problem
The distributor runs orders in spreadsheets and an old desktop system. Invoices are typed after the fact, customers
exceed credit without anyone noticing, payments aren't matched to invoices, and finance doesn't trust the AR number.
The request was "an invoicing screen"; the real problem is cash, so v1 covers the whole loop (see
[`docs/requirements.md`](docs/requirements.md) for user stories, acceptance criteria and trade-offs).

## Results (from the last `./run_all.sh`)
| Area | Result |
|---|---|
| Automated tests | **46 passed** (functional, integration, migration, data quality, reports) |
| Legacy migration | **418** order rows read → **15** exact duplicates removed, **377** loaded, **26** rejected with reasons |
| Reconciliation | **5/5** control checks pass: legacy ₹4,26,33,403.89 = migrated ₹4,10,22,890.41 + rejected ₹16,10,513.48, **₹0.00 unexplained** |
| Order lines | 1,040 read → 963 loaded, 3 duplicates, 19 rejected (orphans, unknown SKU, negative qty), 55 on rejected orders |
| Data quality | **16/16** checks pass (nulls, FK integrity, negative amounts, totals, invoice/payment consistency) |
| UAT walkthrough | **9/9** steps pass (RBAC, credit block, auto-invoice, webhook retry → delivered on attempt 3, forged signature rejected, idempotent payment) |
| Reports | AR ageing (50 open invoices), revenue vs collections by month, top 10 customers, DSO ≈ 144 days |

Full report: [`reports/reconciliation.md`](reports/reconciliation.md). Dashboard: [`reports/dashboard.html`](reports/dashboard.html).

## Architecture
```mermaid
flowchart LR
    subgraph Legacy
      CSV[Legacy CSV export<br/>dupes, bad dates, ₹/INR/Rs formats, orphans]
    end
    CSV --> ETL[migrate_legacy.py<br/>clean, validate, load]
    ETL --> DB[(SQLite<br/>schema.sql)]
    ETL --> REC[reports/reconciliation.md]
    Users[Sales / Finance / Admin<br/>X-API-Key → role] --> API[FastAPI<br/>orders, approve, cancel, reports]
    API --> WF[Workflow engine<br/>state machine, credit check,<br/>auto-invoice, audit log]
    WF --> DB
    WF --> OB[(webhook_outbox)]
    OB --> DISP[Dispatcher<br/>HMAC-SHA256, Idempotency-Key,<br/>exp. backoff retries]
    DISP --> ACC[Accounting system<br/>mock endpoint]
    DISP -->|exhausted / 4xx| DLQ[(dead_letters)]
    PG[Payment gateway] -->|signed webhook| API
    DB --> DQ[dq_check.py<br/>16 rules, exit code]
    DB --> RPT[reports/*.sql → dashboard.png/html]
```

### Order workflow
```mermaid
stateDiagram-v2
    [*] --> draft: sales creates
    draft --> approved: finance approves (credit check)
    draft --> cancelled: sales cancels
    approved --> invoiced: auto-invoice + invoice.created event
    approved --> cancelled
    invoiced --> paid: signed payment webhook covers balance
    paid --> [*]
    cancelled --> [*]
```

### Data model
```mermaid
erDiagram
    ROLES ||--o{ USERS : has
    CUSTOMERS ||--o{ SALES_ORDERS : places
    SALES_ORDERS ||--|{ ORDER_LINES : contains
    PRODUCTS ||--o{ ORDER_LINES : "sold as"
    SALES_ORDERS ||--o| INVOICES : "billed by"
    INVOICES ||--o{ PAYMENTS : "settled by"
    WEBHOOK_OUTBOX ||--o| DEAD_LETTERS : "fails to"
    CUSTOMERS {
        int id PK
        text code UK
        text name
        int credit_limit_paise
    }
    PRODUCTS {
        int id PK
        text sku UK
        text name
        int unit_price_paise
    }
    SALES_ORDERS {
        int id PK
        text order_no UK
        int customer_id FK
        text order_date
        text status
        int total_paise
        text source
    }
    ORDER_LINES {
        int id PK
        int order_id FK
        int product_id FK
        int qty
        int unit_price_paise
        int line_total_paise
    }
    INVOICES {
        int id PK
        text invoice_no UK
        int order_id FK
        text invoice_date
        text due_date
        int amount_paise
    }
    PAYMENTS {
        int id PK
        int invoice_id FK
        int amount_paise
        text paid_at
        text external_ref UK
    }
    USERS {
        int id PK
        text username
        text role FK
        text api_key UK
    }
    ROLES {
        text role PK
        text description
    }
    WEBHOOK_OUTBOX {
        int id PK
        text event_type
        text payload
        text idempotency_key UK
        text status
        int attempts
    }
    DEAD_LETTERS {
        int id PK
        int outbox_id FK
        text error
        int attempts
    }
```
Money is stored as **integer paise** so totals reconcile exactly. Every state change is written to `audit_log`.

## Roles and permissions
| Endpoint | admin | sales | finance |
|---|---|---|---|
| `POST /customers`, `POST /products` | ✅ | ❌ | ❌ |
| `POST /orders`, `POST /orders/{id}/cancel` | ✅ | ✅ | ❌ |
| `POST /orders/{id}/approve` | ✅ | ❌ | ✅ |
| `GET /reports/{name}` | ✅ | ❌ | ✅ |
| `GET /orders/{id}`, `GET /customers` | ✅ | ✅ | ✅ |
| `POST /webhooks/payments` | HMAC signature instead of API key |

## Integrations
- **Outbound** (`app/integrations.py`): events are written to an **outbox** in the same transaction as the business
  change, then delivered with an `X-Signature: sha256=<HMAC>` header and a deterministic `Idempotency-Key`.
  Timeouts, 5xx, 408 and 429 are retried with exponential backoff (0.5s, 1s, 2s, ...); other 4xx fail fast. Exhausted
  events land in `dead_letters` with the error and can be replayed with `replay_dead_letters()` after the root cause is fixed.
- **Inbound** (`POST /webhooks/payments`): signature verified with constant-time compare before parsing; idempotent on
  `external_ref`; partial payments supported; overpayment rejected.
- **Logging**: structured JSON lines (`app/logging_util.py`), e.g.
  `{"level": "WARNING", "msg": "webhook_attempt_failed", "outbox_id": 1, "attempt": 1, "error": "HTTP 503"}`.

## Legacy migration
`scripts/generate_legacy.py` creates a reproducible (seed 42) messy export: exact duplicate rows, conflicting duplicate
order numbers, three date formats plus invalid dates (`31/02/2025`, `TBD`), `₹1,234.50` / `INR` / `Rs.` amounts, junk
amounts (`#VALUE!`), unknown customers, orphan lines, unknown SKUs, negative quantities and header totals that don't
match their lines. `scripts/migrate_legacy.py` cleans and loads it, and proves the result with control totals.
The migrated total is **re-read from the database**, not taken from the ETL's own counters.

## How to run
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run_all.sh                                   # everything, end to end
.venv/bin/uvicorn app.main:app --reload        # API at http://127.0.0.1:8000/docs
.venv/bin/python scripts/dq_check.py --json    # data-quality gate on its own
```
Demo API keys: `admin-demo-key`, `sales-demo-key`, `finance-demo-key` (override with env vars; see the checklist).

## Repository layout
```
app/            FastAPI app, workflow engine, integrations, JSON logging, DB helpers
schema.sql      relational schema with constraints and indexes
scripts/        generate_legacy, migrate_legacy (+ reconciliation), dq_check, build_reports, demo_workflow
reports/        *.sql reports, reconciliation.md, dashboard.png/html, test_results.txt
tests/          46 pytest tests
docs/           requirements.md, test_plan.md (UAT cases), deployment_checklist.md (+ runbook)
run_all.sh      one-command pipeline
```

## Notes
- The data is synthetic; the company is fictional.
- Built with AI coding tools; I reviewed the code and checked every number in this README against the actual run output.

## License
MIT © Harshal Palande
