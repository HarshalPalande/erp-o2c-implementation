#!/usr/bin/env bash
# One command: seed legacy data -> fresh DB -> migrate + reconcile -> data quality -> UAT demo -> tests -> reports.
# Fails fast: any failing step stops the run with a non-zero exit code.
set -euo pipefail
cd "$(dirname "$0")"
PY="${PYTHON:-python3}"
[ -x .venv/bin/python ] && PY=.venv/bin/python
export ERP_DB="${ERP_DB:-data/erp.db}"
export ERP_LOG_FILE="${ERP_LOG_FILE:-data/app.jsonl}"
mkdir -p data reports
rm -f "$ERP_DB" "$ERP_LOG_FILE"

echo "== 1/6 generate messy legacy export (seed 42)"
$PY scripts/generate_legacy.py --seed 42

echo "== 2/6 migrate + reconcile -> reports/reconciliation.md"
$PY scripts/migrate_legacy.py 2>/dev/null

echo "== 3/6 data-quality checks"
$PY scripts/dq_check.py

echo "== 4/6 end-to-end workflow walkthrough (order -> invoice -> webhooks -> paid)"
$PY scripts/demo_workflow.py 2>/dev/null

echo "== 5/6 automated tests"
$PY -m pytest -q | tee reports/test_results.txt

echo "== 6/6 SQL reports + dashboard -> reports/dashboard.png, reports/dashboard.html"
$PY scripts/build_reports.py --as-of 2026-12-09

echo "ALL STEPS PASSED"
