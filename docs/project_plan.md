# Delivery plan, risks and status (format I would use with a customer)

Customer: fictional FMCG distributor, Pune. Dates are relative to kickoff (W1 = week 1). Scope is `docs/requirements.md`.

## Milestones
| # | Milestone | Week | Done when (proof) | Depends on |
|---|---|---|---|---|
| M1 | Requirements and acceptance criteria signed off | W1 | `docs/requirements.md` approved by finance and sales leads | Workshop with users |
| M2 | Data model, workflow and roles built | W1-2 | Functional tests green; RBAC matrix verified | M1 |
| M3 | Legacy data migrated and reconciled | W2-3 | 5/5 control checks, ₹0.00 unexplained; rejected-rows list sent to customer | Export from customer (risk R1) |
| M4 | Integrations live in UAT | W3 | Signed webhooks delivered with retry; payment webhook idempotent | Receiver endpoint + secrets (R2) |
| M5 | UAT passed | W3-4 | 100% of `docs/test_plan.md` cases pass; defects triaged | M2-M4 |
| M6 | Go-live and hypercare | W4-5 | Deployment checklist complete; 0 dead letters for 5 days | M5 |

## Risk register
| ID | Risk | Likelihood | Impact | Mitigation | Owner | Trigger |
|---|---|---|---|---|---|---|
| R1 | Customer export arrives late or with changed columns | High | High | Run the field mapper on a sample in W1; migration blocks on unconfirmed mappings (Runbook incident 3) | Me | No sample by end of W1 |
| R2 | Receiving system endpoint or secrets not ready | Medium | High | Ship the mock accounting endpoint; agree secret exchange in W1 | Customer IT | No endpoint by W2 |
| R3 | Users want to approve orders by phone or Excel | Medium | Medium | Confirm in M1 workshop; keep API-first so a UI can follow | Me | Scope change request |
| R4 | Rejected legacy rows are disputed | Medium | Medium | Every rejection has a reason in `reconciliation.md`; agree fix-at-source vs drop | Finance lead | Disagreement on totals |
| R5 | Credit policy differs by customer segment | Medium | Medium | Was out of scope for v1. **Change request CR-1 (per-customer payment terms and credit policy) done in v4**: `customers.payment_terms_days`, `customers.credit_policy` | Me | Closed: delivered and tested |

## Definition of done
Code reviewed, tests green in CI, docs updated (runbook, checklist), reconciliation signed by customer, someone other
than me has run the deployment checklist once.

## Sample weekly status update (W3)
> **Status: AMBER.** Migration done and reconciled; integration UAT is waiting on one dependency.
> - **Done:** Legacy migration (377 of 418 orders loaded; 26 rejected with reasons; ₹0.00 unexplained). 16/16 data-quality checks pass. Credit-limit race condition found in internal review and fixed, with a regression test.
> - **Next week:** Accounting endpoint UAT, payment webhook with the gateway, UAT sessions (3 users).
> - **Risks:** R2: accounting endpoint and signing secret not received (asked on Mon, again Wed). If not received by Fri, M4 moves one week and go-live to W6.
> - **Needed from you:** Endpoint URL + secret from your IT team by Friday; confirm which of the 26 rejected rows should be fixed at source.
> - **Decisions made:** Payment terms default to 30 days. Change request CR-1 (per-customer terms and credit policy) is **done**: terms are now a customer attribute, and customer B runs net 45 / net 60 with no code change.
