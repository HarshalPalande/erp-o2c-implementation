#!/usr/bin/env bash
# One command: seed legacy data -> map fields -> fresh DB -> migrate + reconcile -> data quality -> UAT demo -> tests -> reports.
# Fails fast: any failing step stops the run with a non-zero exit code.
set -euo pipefail
cd "$(dirname "$0")"
PY="${PYTHON:-python3}"
[ -x .venv/bin/python ] && PY=.venv/bin/python
export ERP_DB="${ERP_DB:-data/erp.db}"
export ERP_LOG_FILE="${ERP_LOG_FILE:-data/app.jsonl}"
mkdir -p data reports
rm -f "$ERP_DB" "$ERP_LOG_FILE"

echo "== 1/8 generate messy legacy export (seed 42)"
$PY scripts/generate_legacy.py --seed 42

echo "== 2/8 AI-assisted field mapping -> reports/mapping_spec.json, reports/mapping_report.md"
$PY scripts/ai_field_mapper.py --overrides config/mapping_overrides.json

echo "== 3/8 migrate (consumes the mapping spec) + reconcile -> reports/reconciliation.md"
$PY scripts/migrate_legacy.py 2>/dev/null

echo "== 4/8 data-quality checks"
$PY scripts/dq_check.py

echo "== 5/8 end-to-end workflow walkthrough (order -> invoice -> webhooks -> paid)"
$PY scripts/demo_workflow.py 2>/dev/null

echo "== 6/8 automated tests"
$PY -m pytest -q | tee reports/test_results.txt

echo "== 7/8 SQL reports + dashboard -> reports/dashboard.png, reports/dashboard.html"
$PY scripts/build_reports.py --as-of 2026-12-09


echo "== 8/8 summary"
$PY -c "import json;d=json.load(open('reports/mapping_spec.json'));print('mapping: flagged',d['needs_review']+d['reviewed'],'confirmed',d['reviewed'],'pending',d['needs_review'])"
echo "ALL STEPS PASSED"
