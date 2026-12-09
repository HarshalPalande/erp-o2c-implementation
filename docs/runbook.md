# Runbook: three incidents, each reproduced by an automated test

Observability first: `GET /health` (open; `degraded` when dead letters exist) and `GET /metrics` (admin/finance key)
return JSON: webhook delivered / pending / dead / retries, dead-letter total, orders by status, payments, open AR and
the last migration run (row counts, reconciliation checks, mapping columns still needing review). Logs are JSON lines;
useful `msg` values: `webhook_attempt_failed`, `webhook_dead_lettered`, `inbound_signature_invalid`,
`credit_check_failed`, `permission_denied`, `migration_complete`.

## Incident 1: invoices stop appearing in the accounting system
- **Symptom:** `/health` shows `"status": "degraded"`; `/metrics` shows `webhooks.dead > 0`.
- **Triage:** `SELECT event_type, error, attempts FROM dead_letters;`
  - `HTTP 401` after **1 attempt** (4xx are never retried): the shared signing secret differs. Root cause is configuration, not the network.
  - `HTTP 503` / `ConnectionError` after **N attempts**: the receiver was down longer than the backoff window (0.5s, 1s, 2s, 4s).
- **Fix:** align `ERP_OUTBOUND_SECRET` with the receiver (or wait for the receiver to recover), then `replay_dead_letters(conn)` and run the dispatcher. The deterministic `Idempotency-Key` means the receiver ignores anything it already has.
- **Related symptom:** `401 rejected: stale timestamp` on a correctly signed webhook means the sender's clock is more than 300 s off. Fix NTP on the sender; do not widen the tolerance.
- **Prove it:** `tests/test_observability_incidents.py::test_incident_1_secret_mismatch_dead_letters_then_replay`.
- **Prevent:** alert on `dead_letters_total > 0`; exchange secrets before go-live (deployment checklist, section 1).

## Incident 2: payments are not closing invoices
- **Symptom:** gateway reports delivered webhooks; invoices stay `invoiced`; logs show `inbound_signature_invalid`; responses are 401.
- **Root cause:** the gateway rotated its signing secret; the ERP still verifies with the old one. (The 401 is correct behaviour: unsigned or wrongly signed payment data must never be applied.)
- **Fix:** set the new `ERP_INBOUND_SECRET`, restart, ask the gateway to resend the failed events. Re-sends are safe: payments are idempotent on `external_ref`.
- **Prove it:** `test_incident_2_rotated_gateway_secret`.
- **Prevent:** secret rotation is a dated line in the change calendar; add a post-rotation smoke payment to the checklist.

## Incident 3: a new legacy export fails or loads wrong data
- **Symptom:** `scripts/migrate_legacy.py` exits 2 with `MIGRATION BLOCKED: mapping needs human review`, or a reconciliation check fails.
- **Root cause (typical):** the customer's export renamed or added a column (format drift). The field mapper cannot map it confidently, so the migration refuses to guess. A silent wrong mapping (for example loading a quantity as an amount) is the expensive failure; blocking is the safe one.
- **Fix:** open `reports/mapping_report.md`, look at the flagged column, its detected value type and alternatives, decide the correct target, record it in `config/mapping_overrides.json`, rerun `./run_all.sh`. Reconciliation must show 0.00 unexplained difference before sign-off. Rejected rows go back to the customer from `reports/reconciliation.md`.
- **Prove it:** `test_incident_3_header_drift_blocks_migration_instead_of_loading_wrong_data`.
- **Prevent:** ask for the export spec up front; run the mapper on a sample file during discovery, not on go-live day.
