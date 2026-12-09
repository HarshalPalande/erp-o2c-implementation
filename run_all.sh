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

pipeline() {

echo "== 1/10 generate messy legacy export (seed 42)"
$PY scripts/generate_legacy.py --seed 42

echo "== 2/10 AI-assisted field mapping -> reports/mapping_spec.json, reports/mapping_report.md"
$PY scripts/ai_field_mapper.py --overrides config/mapping_overrides.json

echo "== 3/10 migrate (consumes the mapping spec) + reconcile -> reports/reconciliation.md"
$PY scripts/migrate_legacy.py 2>/dev/null

echo "== 4/10 data-quality checks"
$PY scripts/dq_check.py

echo "== 5/10 end-to-end workflow walkthrough (order -> invoice -> webhooks -> paid)"
$PY scripts/demo_workflow.py 2>/dev/null

echo "== 6/10 automated tests"
$PY -m pytest -q | tee reports/test_results.txt

echo "== 7/10 SQL reports + dashboard -> reports/dashboard.png, reports/dashboard.html"
$PY scripts/build_reports.py --as-of 2026-12-09

echo "== 8/10 agent-ready API: docs/openapi.json + docs/agent_tools.json"
$PY scripts/export_agent_docs.py

echo "== 9/10 second customer: different export layout, same pipeline (0 code changes)"
$PY scripts/make_customer_b.py
./scripts/onboard_customer.sh customer_b data/customer_b

echo "== 10/10 summary"
$PY -c "import json;d=json.load(open('reports/mapping_spec.json'));print('mapping: flagged',d['needs_review']+d['reviewed'],'confirmed',d['reviewed'],'pending',d['needs_review'])"
echo "ALL STEPS PASSED"
}

# Run the pipeline, keep its output in data/run_all.log (the README summary image is drawn from that real log).
pipeline 2>&1 | tee data/run_all.log
$PY scripts/build_screenshots.py --log data/run_all.log
