# ERP Order-to-Cash Implementation

[![CI](https://github.com/HarshalPalande/erp-o2c-implementation/actions/workflows/ci.yml/badge.svg)](https://github.com/HarshalPalande/erp-o2c-implementation/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue) ![Tests](https://img.shields.io/badge/tests-114%20passing-brightgreen) ![License](https://img.shields.io/badge/license-MIT-lightgrey)

An end-to-end **Order-to-Cash (O2C)** implementation for a fictional FMCG distributor in Pune, built the way an
implementation engineer would deliver it to a customer: data model, workflow automation, roles and permissions,
integrations, legacy data migration with reconciliation, data-quality gates, reports, tests and a deployment checklist.

**One command runs everything:** `./run_all.sh` (generate legacy data → AI-assisted field mapping → migrate + reconcile →
data-quality checks → end-to-end workflow walkthrough → tests → reports). It exits non-zero if any step fails.

| | |
|---|---|
| ![Dashboard](docs/img/dashboard.png) | ![Reconciliation](docs/img/reconciliation.png) |
| **Dashboard** from the SQL reports (`reports/*.sql`) | **Reconciliation**: legacy = migrated + rejected, ₹0.00 unexplained |

![Output of ./run_all.sh](docs/img/run_all.png)

*All three images are rendered from real output by `scripts/build_screenshots.py` (the last one is the captured log of `./run_all.sh`). There is no CI screenshot on purpose: the badge above is the evidence.*

## Live demo
**Streamlit app: _URL to be added after deployment_** (`streamlit_app.py`, deploys on Streamlit Community Cloud from `requirements.txt`).
On first load it builds the whole thing from scratch in a temp directory: seeded messy legacy export → field mapping → migration →
reconciliation → data quality. Tabs: overview KPIs and charts, migration and reconciliation, the AI field mapper (customer A or B),
an **interactive order workflow** (create an order, approve it and hit the credit-limit block, record a partial or full payment, watch
the outbox and dead letters) and data quality. Run it locally with `streamlit run streamlit_app.py`. The data is synthetic.

## Why this matters: implementation playbook
Most ERP projects fail in the unglamorous middle: unclear requirements, dirty legacy data, and integrations that work
only on the happy path. This repo is a worked example of how I would run that middle, in the order I would run it:

1. **Discover and question the request.** "An invoicing screen" became the full order → invoice → cash loop, with explicit out-of-scope items ([`docs/requirements.md`](docs/requirements.md)).
2. **Model and configure.** Schema, state machine, credit-limit rule, auto-invoice automation, roles ([`schema.sql`](schema.sql), `app/workflow.py`).
3. **Profile and map legacy data before loading it.** The field mapper proposes `legacy column → target field` with a confidence score, flags what it is unsure about, and the migration refuses to run on unconfirmed mappings.
4. **Migrate with proof.** Control totals tie legacy to migrated plus rejected, to the paisa; rejected rows go back to the customer with reasons.
5. **Integrate defensively.** Signed requests, idempotency keys, retries with backoff, dead letters, replay.
6. **Test like the customer will.** Functional, integration, data-quality and UAT cases with acceptance criteria ([`docs/test_plan.md`](docs/test_plan.md)).
7. **Deploy repeatably and operate.** [`docs/deployment_checklist.md`](docs/deployment_checklist.md), `/health` + `/metrics`, and a [`runbook`](docs/runbook.md) whose three incidents are each reproduced by a test.

## The problem
The distributor runs orders in spreadsheets and an old desktop system. Invoices are typed after the fact, customers
exceed credit without anyone noticing, payments aren't matched to invoices, and finance doesn't trust the AR number.
The request was "an invoicing screen"; the real problem is cash, so v1 covers the whole loop (see
[`docs/requirements.md`](docs/requirements.md) for user stories, acceptance criteria and trade-offs).

## Results (from the last `./run_all.sh`)
| Area | Result |
|---|---|
| Automated tests | **114 passed** (functional, integration, signed-webhook timestamps, per-customer rules, partial payments, agent docs, mapper, migration, data quality, observability, incidents, concurrency, second customer, Streamlit app) |
| AI field mapper | **16/16** legacy columns mapped to the right target field; **3** below the 0.65 confidence threshold were flagged for review (and confirmed in `config/mapping_overrides.json`); LLM hook skipped (no key) |
| Anomaly flags | **9** order totals flagged by z-score / IQR for review (warnings, not failures) |
| Legacy migration | **418** order rows read → **15** exact duplicates removed, **377** loaded, **26** rejected with reasons |
| Reconciliation | **5/5** control checks pass: legacy ₹4,26,33,403.89 = migrated ₹4,10,22,890.41 + rejected ₹16,10,513.48, **₹0.00 unexplained** |
| Order lines | 1,040 read → 963 loaded, 3 duplicates, 19 rejected (orphans, unknown SKU, negative qty), 55 on rejected orders |
| Data quality | **16/16** checks pass (nulls, FK integrity, negative amounts, totals, invoice/payment consistency) |
| UAT walkthrough | **11/11** steps pass (RBAC, credit block, auto-invoice, webhook retry → delivered on attempt 3, forged and stale signatures rejected, partial then full payment, idempotent replay) |
| Reports | AR ageing (50 open invoices), revenue vs collections by month, top 10 customers, DSO ≈ 144 days |
| Concurrency | Review found two simultaneous approvals could both pass the credit check. Fixed with a write lock; regression tests **fail without the fix** and pass with it |
| Second customer | Different ERP export layout onboarded with **0 code changes**: 9 of 16 columns auto-mapped, 7 confirmed by a human, identical reconciliation (377 loaded, 5/5 checks) |
| Performance | Reports measured at 50k and 500k invoiced orders (`scripts/perf_check.py`): 24-56 ms and 253-1,464 ms; see [`docs/design_decisions.md`](docs/design_decisions.md) |

**About DSO ≈ 144 days:** open AR ÷ last-90-day revenue × 90. The synthetic data leaves many old invoices unpaid (45% of open AR is 90+ days past due). On real data I would first check unmatched payments, credit notes and disputes before calling it a collections problem ([details](docs/design_decisions.md)).

Full report: [`reports/reconciliation.md`](reports/reconciliation.md). Dashboard: [`reports/dashboard.html`](reports/dashboard.html).

## What's new in v4
| Change | What it does | Where |
|---|---|---|
| **Per-customer rules** | `payment_terms_days` (0-365, default 30) and `credit_policy` (`enforce` blocks over-limit approvals, `monitor` allows and writes an audit entry) are customer columns. Set them with `PATCH /customers/{code}/config`, at creation, or per customer in a rules file used by migration. Replaces the `PAYMENT_TERMS_DAYS` constant; platform gap #4 is closed | `schema.sql`, `app/workflow.py`, `config/customer_rules.json`, `customers/customer_b/customer_rules.json` |
| **Signed timestamps** | Inbound and outbound webhooks send `X-Timestamp`; the HMAC covers `timestamp.body`; requests more than ±300 s from server time are rejected (`stale timestamp`). Tampered body or timestamp fails as `bad signature`. Retries are re-signed. "No timestamp" is gone from the known weaknesses | `app/integrations.py`, tests in `tests/test_integrations.py` |
| **`partially_paid`** | Partial payments move an order `invoiced → partially_paid`; the payment that reaches the invoice amount moves it to `paid`. AR ageing, DSO, credit exposure and the data-quality check count the unpaid balance | `app/workflow.py`, state diagram below |
| **Agent-ready API** | OpenAPI spec and tool definitions for an LLM agent (see [APIs for agents](#apis-for-agents)), plus `POST /payments` for finance users | `docs/openapi.json`, `docs/agent_tools.json` |
| **Demo and images** | Streamlit app and README images rendered from real output | `streamlit_app.py`, `scripts/build_screenshots.py` |
| **Earlier hardening (v3)** | Credit-limit race fix with regression tests, outbox dispatcher, fail-closed production config, second-customer onboarding, performance measurements | see below |

Test count went from 81 to **114**. Notes: a v3 database is upgraded in place for the two customer columns, but widening the order-status
CHECK for `partially_paid` needs a table rebuild or a fresh load (see [`docs/design_decisions.md`](docs/design_decisions.md)).

## Architecture
```mermaid
flowchart LR
    subgraph Legacy
      CSV[Legacy CSV export<br/>dupes, bad dates, ₹/INR/Rs formats, orphans]
    end
    CSV --> MAP[ai_field_mapper.py<br/>confidence + human review]
    MAP --> ETL[migrate_legacy.py<br/>clean, validate, load]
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
    DB --> DQ[dq_check.py<br/>16 rules + anomaly flags]
    API --> MET["health and metrics endpoints"]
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
    invoiced --> partially_paid: first partial payment
    invoiced --> paid: one payment covers the balance
    partially_paid --> paid: payments reach the invoice amount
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
| `POST /customers`, `POST /products`, `PATCH /customers/{code}/config` | ✅ | ❌ | ❌ |
| `POST /orders`, `POST /orders/{id}/cancel` | ✅ | ✅ | ❌ |
| `POST /orders/{id}/approve` | ✅ | ❌ | ✅ |
| `GET /reports/{name}` | ✅ | ❌ | ✅ |
| `GET /orders/{id}`, `GET /customers` | ✅ | ✅ | ✅ |
| `POST /payments` (record a payment by hand) | ✅ | ❌ | ✅ |
| `POST /webhooks/payments` | HMAC signature + timestamp instead of API key |

## Integrations
- **Outbound** (`app/integrations.py`): events are written to an **outbox** in the same transaction as the business
  change, then delivered with `X-Timestamp` and `X-Signature: sha256=<HMAC of "timestamp.body">` headers and a deterministic `Idempotency-Key`.
  Timeouts, 5xx, 408 and 429 are retried with exponential backoff (0.5s, 1s, 2s, ...); other 4xx fail fast. Exhausted
  events land in `dead_letters` with the error and can be replayed with `replay_dead_letters()` after the root cause is fixed.
- **Inbound** (`POST /webhooks/payments`): signature and timestamp (±300 s) verified with constant-time compare before parsing;
  idempotent on `external_ref`; partial payments supported (`partially_paid`); overpayment rejected. A replay inside the 5-minute
  window is harmless because of the `external_ref` idempotency.
- **Logging**: structured JSON lines (`app/logging_util.py`), e.g.
  `{"level": "WARNING", "msg": "webhook_attempt_failed", "outbox_id": 1, "attempt": 1, "error": "HTTP 503"}`.

## AI-assisted migration mapping
`scripts/ai_field_mapper.py` reads the messy legacy headers (`CUST_NO`, `ORD_AMT`, `PYMT_DT`, `ITEM_CD`...) and proposes
a mapping to the target schema. It is **offline and deterministic** (no model download, no network):

- **Name signal:** abbreviation expansion (`cust → customer`, `dt → date`), character-trigram TF-IDF cosine and `difflib` ratio against a short description of each target field.
- **Value signal:** profiles what the values look like (date formats, ₹/INR/Rs money, integers, ID-like codes, small status vocabularies) and checks it against the type the target field expects.
- `confidence = 0.55 × name + 0.45 × value-profile`. Below **0.65** the column is flagged `needs_review`; the migration **blocks** until a human confirms it in [`config/mapping_overrides.json`](config/mapping_overrides.json).
- Output: [`reports/mapping_spec.json`](reports/mapping_spec.json) (consumed by `migrate_legacy.py`) and a readable [`reports/mapping_report.md`](reports/mapping_report.md).
- **Optional LLM hook:** with `OPENAI_API_KEY` (+ `OPENAI_BASE_URL`, `OPENAI_MODEL` for any OpenAI-compatible endpoint) flagged columns get an `llm_suggestion`. It is only a suggestion; a human decision is still required. It is skipped without a key, and all numbers in this README come from the offline model.

Honest limits: it is a heuristic, not a trained model, and works on column names and value shapes only. The three reviewed
mappings in the override file confirm what the model proposed; the review step is the point.

## Legacy migration
`scripts/generate_legacy.py` creates a reproducible (seed 42) messy export: exact duplicate rows, conflicting duplicate
order numbers, three date formats plus invalid dates (`31/02/2025`, `TBD`), `₹1,234.50` / `INR` / `Rs.` amounts, junk
amounts (`#VALUE!`), unknown customers, orphan lines, unknown SKUs, negative quantities and header totals that don't
match their lines. `scripts/migrate_legacy.py` cleans and loads it, and proves the result with control totals.
The migrated total is **re-read from the database**, not taken from the ETL's own counters.

## Correctness under concurrency
Approvals, payments and order numbering take SQLite's write lock (`BEGIN IMMEDIATE`) **before** reading the data they decide on.
A review of my own code found that two simultaneous approvals could both pass the credit check and invoice ₹1,200 against a
₹1,000 limit. `tests/test_concurrency_and_config.py` reproduces this (it fails with the lock removed) and also covers
duplicate order numbers and overpayment races. On PostgreSQL the same idea is `SELECT ... FOR UPDATE`.
`ERP_ENV=production` makes the app refuse to start with demo keys or default secrets (`app/config.py`).

## Outbound events need a worker
The API only queues events in the outbox (same transaction as the invoice). `scripts/dispatcher.py` delivers them with
retries and dead letters, so a slow receiver never slows an approval. `docker-compose.yml` runs the API and the worker together.

## Second customer, same pipeline
`scripts/make_customer_b.py` rewrites the export in another ERP's vocabulary (`Party Code`, `Doc Date`, `Net Value`...).
`scripts/onboard_customer.sh customer_b data/customer_b` maps, blocks on low-confidence columns, migrates, reconciles and runs
the data-quality gate into its own database and `reports/customer_b/`. Without the 7 confirmations in
`customers/customer_b/overrides.json` it refuses to load. [`docs/platform_gaps.md`](docs/platform_gaps.md) lists what this
build suggests a platform should provide natively; [`docs/project_plan.md`](docs/project_plan.md) has the plan, risks and a sample status update.

## Per-customer rules
Payment terms and credit policy live on the customer, not in code. Defaults: 30 days, `enforce`. The migration reads an optional
rules file (`{"defaults": {...}, "customers": {"C002": {"payment_terms_days": 60}}}`, validated in `app/config.py`):
customer B runs net 45 with two net-60 buyers and one monitor-only buyer, and its reconciliation is still identical to customer A's
(the rules change due dates, not totals).

## APIs for agents
`docs/openapi.json` is the FastAPI spec exactly as the app serves it at `/openapi.json`; a test fails if it drifts from the code.
`docs/agent_tools.json` describes four endpoints as LLM function/tool definitions (OpenAI-style `tools`, plus an `http` block with
method, path and the role needed): `create_order`, `approve_order`, `record_payment`, `get_ar_ageing`. Regenerate both with
`python scripts/export_agent_docs.py` (also run by `./run_all.sh`). A test checks every tool against the spec. Authentication is the same
`X-API-Key` with server-side roles, so an agent holding a sales key cannot approve orders. **No agent has been run against these
definitions**; they are documentation that is kept honest by tests, not evidence of an agent integration.

## Observability
`GET /health` (database ok, pending outbox, dead letters; `degraded` if any dead letters) and `GET /metrics` (admin/finance key):
webhook delivered/pending/dead/retries, dead-letter total, orders by status, payments, open AR, last migration run.
See [`docs/runbook.md`](docs/runbook.md) for three incidents with root cause and fix, each covered by a test.

## CI
[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs the whole `./run_all.sh` pipeline on every push and pull
request (Python 3.11 and 3.12) and uploads `reports/` as an artifact.

## How to run
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run_all.sh                                   # everything, end to end
streamlit run streamlit_app.py                 # interactive demo at http://localhost:8501
.venv/bin/uvicorn app.main:app --reload        # API at http://127.0.0.1:8000/docs
.venv/bin/python scripts/dq_check.py --json    # data-quality gate on its own
docker compose up --build                      # API + outbox worker
```
Demo API keys: `admin-demo-key`, `sales-demo-key`, `finance-demo-key` (override with env vars; see the checklist).

## Repository layout
```
app/            FastAPI app, workflow engine, integrations, JSON logging, DB helpers
schema.sql      relational schema with constraints and indexes
scripts/        generate_legacy, ai_field_mapper, migrate_legacy (+ reconciliation), dq_check (+ anomaly flags), build_reports, demo_workflow,
                dispatcher (outbox worker), onboard_customer.sh + make_customer_b (2nd customer), perf_check
config/         mapping_overrides.json (human review decisions), customer_rules.json (payment terms / credit policy)
customers/      per-customer mapping confirmations and rules (customer_b)
.github/        workflows/ci.yml
reports/        *.sql reports, reconciliation.md, mapping_spec.json, mapping_report.md, dashboard.png/html, test_results.txt
tests/          114 pytest tests
docs/           openapi.json, agent_tools.json, img/ (README images), requirements.md, test_plan.md, deployment_checklist.md, runbook.md, design_decisions.md, platform_gaps.md, project_plan.md
Dockerfile, docker-compose.yml   API + outbox worker
streamlit_app.py  live demo (Streamlit Community Cloud ready)
run_all.sh      one-command pipeline
```

## Notes
- The data is synthetic; the company is fictional.
- Built with AI coding tools; I reviewed the code and checked every number in this README against the actual run output.

## License
MIT © Harshal Palande
