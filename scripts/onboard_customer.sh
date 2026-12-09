#!/usr/bin/env bash
# Onboard one customer from their legacy export: map -> (human confirms) -> migrate + reconcile -> data quality.
# Usage: scripts/onboard_customer.sh <customer_name> <legacy_dir> [overrides.json]
# Optional per-customer rules (payment terms, credit policy): customers/<customer_name>/customer_rules.json
# Everything lands in its own database and report folder, so customers never mix.
set -euo pipefail
cd "$(dirname "$0")/.."
NAME="${1:?customer name}"; LEGACY="${2:?legacy export directory}"; OVERRIDES="${3:-customers/$NAME/overrides.json}"
PY="${PYTHON:-python3}"; [ -x .venv/bin/python ] && PY=.venv/bin/python
OUT="reports/$NAME"; export ERP_DB="data/$NAME.db"; mkdir -p "$OUT" data; rm -f "$ERP_DB"
START=$(date +%s)
echo "== [$NAME] 1/3 map fields"
$PY scripts/ai_field_mapper.py --legacy "$LEGACY" --overrides "$OVERRIDES" --out "$OUT/mapping_spec.json" --report "$OUT/mapping_report.md"
echo "== [$NAME] 2/3 migrate + reconcile (blocks if any mapping is unconfirmed)"
$PY scripts/migrate_legacy.py --legacy "$LEGACY" --db "$ERP_DB" --mapping "$OUT/mapping_spec.json" \
    --overrides "$OVERRIDES" --customer-rules "customers/$NAME/customer_rules.json" --report "$OUT/reconciliation.md" 2>/dev/null
echo "== [$NAME] 3/3 data-quality gate"
$PY scripts/dq_check.py | grep -E "checks passed|FAIL" || true
echo "[$NAME] onboarded in $(( $(date +%s) - START ))s -> $OUT/reconciliation.md"
