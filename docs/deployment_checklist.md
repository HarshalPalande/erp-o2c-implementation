# Deployment checklist (repeatable per customer / environment)

Use one copy per customer per environment (dev → UAT → prod). Each item has an owner and a check that proves it.

## 1. Before
- [ ] Requirements and acceptance criteria signed off (`docs/requirements.md`)
- [ ] Environment variables set: `ERP_DB`, `ERP_OUTBOUND_SECRET`, `ERP_INBOUND_SECRET`, `ERP_ADMIN_KEY`, `ERP_SALES_KEY`, `ERP_FINANCE_KEY`, `ERP_LOG_FILE`, `ERP_ACCOUNTING_URL`, and **`ERP_ENV=production`** (the app refuses to start in production with demo keys or default secrets; never reuse demo keys outside dev)
- [ ] Webhook secrets exchanged with the payment gateway and accounting system over a secure channel
- [ ] Accounting endpoint URL confirmed and reachable from the server
- [ ] Legacy export received; file names and columns match `scripts/migrate_legacy.py`
- [ ] Back up the target database

## 2. Deploy
- [ ] `pip install -r requirements.txt` in a fresh virtualenv
- [ ] Apply `schema.sql` (idempotent: `CREATE TABLE IF NOT EXISTS`)
- [ ] Run `scripts/migrate_legacy.py` → **all reconciliation checks PASS**, unexplained difference ₹0.00
- [ ] Send `reports/reconciliation.md` rejected-rows list to the customer; agree what is fixed at source vs. dropped
- [ ] Run `scripts/dq_check.py` → exit code 0
- [ ] `python -m pytest -q` → all pass
- [ ] Start API: `uvicorn app.main:app --host 0.0.0.0 --port 8000`; `GET /health` returns ok
- [ ] Start the outbox worker: `python scripts/dispatcher.py --interval 5` (without it, events queue but never leave); confirm `webhook_outbox.pending` drains
- [ ] New customer? `scripts/onboard_customer.sh <name> <export_dir>`: review `reports/<name>/mapping_report.md`, record confirmations in `customers/<name>/overrides.json`, rerun until reconciliation shows ₹0.00 unexplained

## 3. Verify (smoke test in the target environment)
- [ ] Create → approve → invoice one test order; confirm invoice arrives in accounting (check `webhook_outbox.status = 'delivered'`)
- [ ] Send one signed test payment; order becomes `paid`
- [ ] Check roles: sales cannot approve, finance cannot cancel
- [ ] Dashboard builds: `scripts/build_reports.py`

## 4. Monitor (first week)
- [ ] `SELECT COUNT(*) FROM dead_letters` = 0 daily; if not, read `error`, fix root cause, then `replay_dead_letters()`
- [ ] Search JSON logs for `"level": "ERROR"`, `webhook_dead_lettered`, `inbound_signature_invalid`, `permission_denied`
- [ ] `scripts/dq_check.py` scheduled daily; any non-zero exit raises a ticket
- [ ] Re-run AR ageing vs. accounting AR; differences investigated to a root cause

## 5. Rollback
- [ ] Restore the database backup; disable webhooks at the gateway; communicate to the customer with the root cause and next date

## Troubleshooting runbook
| Symptom | Likely root cause | Check |
|---|---|---|
| Invoices missing in accounting | Endpoint down / secret mismatch | `webhook_outbox` status + `dead_letters.error` (HTTP 401 = secret, 5xx/timeouts = endpoint) |
| Payment webhook 401s | Gateway secret rotated | Compare `ERP_INBOUND_SECRET` with gateway config |
| Approval 422 for a good customer | Open AR includes unpaid old invoices | AR ageing report for that customer |
| Reconciliation FAIL | New legacy format | Rejected-rows section of `reports/reconciliation.md` |
