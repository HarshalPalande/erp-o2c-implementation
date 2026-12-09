# Platform gaps: what building this by hand taught me

Written from the seat of an implementation engineer who built Order-to-Cash from scratch. Each item has **evidence from
this repo**, the **customer impact**, and a **proposal**. Items are hypotheses to validate against what a configurable
platform already offers; if the platform covers one, the evidence still shows why customers need it.

| # | Gap | Evidence in this repo | Impact | Frequency | Effort |
|---|---|---|---|---|---|
| 1 | Atomic approval steps (decision + write under one lock) | Review found two simultaneous approvals both passed the credit check (₹1,200 invoiced against a ₹1,000 limit). Fix: `workflow.begin_write`. Tests: `test_concurrency_and_config.py` | Money: customers exceed credit limits | Every approval-style workflow | Low |
| 2 | Reliable outbound integrations as a building block (outbox, signed requests, idempotency keys, backoff, dead letters, replay) | ~120 lines in `app/integrations.py`, plus `runbook.md` Incident 1 | Silent data loss between systems | Every customer integration | Medium |
| 3 | Migration as a product feature: column mapping with confidence, block on unconfirmed mappings, reconciliation report | `ai_field_mapper.py` + `migrate_legacy.py`. Customer B (different headers) needed 7 human confirmations and no code | Wrong data loaded silently; weeks of rework | Every deployment | Medium |
| 4 | ~~Business rules as per-customer configuration, not code~~ **Closed in v4** | Was: `PAYMENT_TERMS_DAYS = 30` constant. Now `customers.payment_terms_days` and `customers.credit_policy` (`enforce` / `monitor`), set via the API (`PATCH /customers/{code}/config`) or per-customer rules files at migration (`config/customer_rules.json`, `customers/customer_b/customer_rules.json`). Tests: `test_v4_features.py`, `test_second_customer.py` | Was: slowed the second and third deployment | Every deployment | Done (Low) |
| 5 | Deployment gates: reconciliation and data-quality checks that block go-live | `dq_check.py` (16 checks) and 5 control totals run in CI, but nothing enforces them at deploy time | Bad data reaches production | Every deployment | Low |
| 6 | Per-deployment health and metrics, plus a fleet view across customers | `/health` and `/metrics` exist per instance; there is no roll-up | Support finds problems after the customer does | Every live system | Medium |
| 7 | Secret and environment hygiene by default | App silently fell back to `dev-*` secrets and demo keys. Fixed with `app/config.py` (refuses to start in production) | Security | Every deployment | Low |
| 8 | ~~Partial-payment state in the data model~~ **Closed in v4** | Orders now move `invoiced → partially_paid → paid`; AR ageing, DSO, credit exposure and the data-quality gate understand the new status | Was: finance could not filter partially paid orders | Any customer with instalments | Done (Low) |

## How I would gather evidence before raising these with a product team
1. Count how many customer projects hit each item (a tally per deployment is enough).
2. Record time lost per item (hours), not opinions.
3. Attach the repro: a failing test (like gap 1) or a before/after diff (like gap 3).
4. Propose the smallest change that removes the work, and name the customer who asked.

## Biggest lever
Gaps 3 and 4 decide whether "the second deployment is faster than the first". `scripts/onboard_customer.sh` shows the
effect: Customer B was onboarded with 0 code changes, 7 confirmations, and the same reconciliation result. Making payment
terms and credit policy configuration (gap 4) is the next step.
