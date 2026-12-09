# Test plan

## Levels
| Level | What | How | Where |
|---|---|---|---|
| Unit / functional | parsing, state machine, credit check, RBAC, validation | pytest | `tests/test_api_workflow.py`, `tests/test_migration_and_quality.py` |
| Integration | outbound webhook (signing, retries, dead letters, replay), mock accounting dedupe, inbound payment webhook | pytest + in-process API | `tests/test_integrations.py` |
| Data | migration reconciliation, data-quality rules, report tie-outs | pytest + `scripts/dq_check.py` | `tests/test_migration_and_quality.py` |
| UAT | business walkthrough below | `scripts/demo_workflow.py` + manual sign-off | this file |

Latest automated run: see `reports/test_results.txt` (70 passed).

## Entry / exit criteria
- Entry: schema applied, legacy export received, demo users provisioned.
- Exit: 100% automated tests pass, mapping spec has 0 unresolved columns, 5/5 reconciliation checks pass, 16/16 data-quality checks pass, UAT cases signed off.

## UAT cases
| ID | Story | Steps | Expected | Result |
|---|---|---|---|---|
| UAT-01 | US-1 | Sales creates order for C001, 2 × P-1001 | Draft order, total = 2 × list price | Pass (demo step 1) |
| UAT-02 | US-8 | Sales tries to approve the order | 403, order stays draft | Pass (demo step 2) |
| UAT-03 | US-2/3 | Finance approves the order | Status `invoiced`, invoice INV-SO-… due in 30 days | Pass (demo step 3) |
| UAT-04 | US-2 | Sales creates a 5,000-unit order; finance approves | 422 credit limit exceeded, order stays draft | Pass (demo step 4) |
| UAT-05 | US-4 | Accounting endpoint down for 2 calls, dispatch outbox | Delivered on attempt 3, no duplicate at receiver | Pass (demo step 5) |
| UAT-06 | US-5 | Send payment webhook with forged signature | 401, no payment recorded | Pass (demo step 6) |
| UAT-07 | US-5 | Send correctly signed payment for full amount | Invoice paid, order `paid` | Pass (demo steps 8-9, via two partial payments) |
| UAT-08 | US-5 | Re-send the same payment notification | `duplicate: true`, one payment row | Pass (demo step 10) |
| UAT-09 | US-6 | Run migration on legacy export | 5/5 reconciliation checks, ₹0.00 unexplained difference | Pass (reports/reconciliation.md) |
| UAT-10 | US-6 | Finance head reviews rejected-rows list | Every rejected row has a reason | Pass |
| UAT-11 | US-7 | Open dashboard | AR ageing, revenue vs collections, top customers, DSO shown | Pass (reports/dashboard.png) |
| UAT-12 | US-8 | Sales opens /reports/ar_ageing | 403 | Pass (automated) |
| UAT-13 | US-6 | Run the field mapper on the legacy headers | 16/16 columns mapped correctly; 3 low-confidence columns flagged and confirmed by reviewer | Pass (reports/mapping_report.md) |
| UAT-14 | US-6 | Rename a legacy column to an unknown name and migrate | Migration blocked, column listed for review | Pass (automated) |
| UAT-15 | Ops | Dead-letter an event, fix the secret, replay | Delivered, `/health` back to ok | Pass (automated) |
| UAT-16 | Integration | Payment webhook signed 10 minutes ago, or with a tampered body or timestamp | 401 (`stale timestamp` / `bad signature`), no payment recorded | Pass (automated) |
| UAT-17 | US-5 | Pay half of an invoice, then the rest | `invoiced → partially_paid → paid`; AR counts only the balance | Pass (automated + demo) |
| UAT-18 | US-2 | Customer with net-60 terms is invoiced; customer on `monitor` exceeds limit | Due date = invoice date + 60; approval allowed and audited | Pass (automated) |

## Defects found while building (and root cause)
| Defect | Root cause | Fix |
|---|---|---|
| Data-quality test could not insert a bad row to prove FK detection | `PRAGMA foreign_keys=OFF` is ignored inside an open transaction | Commit before switching the pragma |
