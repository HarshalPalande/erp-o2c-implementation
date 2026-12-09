"""Tests for the offline AI-assisted field mapper and its integration with the migration."""
import csv
import json
from pathlib import Path

import pytest

from app.db import connect
from scripts.ai_field_mapper import (NameModel, build_spec, column_map, llm_suggest, profile_column, propose,
                                     tokens, unresolved)
from scripts.generate_legacy import generate
from scripts.migrate_legacy import MappingError, migrate

ROOT = Path(__file__).resolve().parent.parent
OVERRIDES = json.loads((ROOT / "config" / "mapping_overrides.json").read_text())


@pytest.fixture(scope="module")
def legacy(tmp_path_factory):
    d = tmp_path_factory.mktemp("map") / "legacy"
    generate(d, seed=42)
    return d


def test_tokens_expand_abbreviations():
    assert tokens("CUST_NO") == ["customer", "number"]
    assert tokens("ORD_DT") == ["order", "date"]
    assert tokens("CreditLimit") == ["credit", "limit"]


@pytest.mark.parametrize("values,expected", [
    (["2025-01-02", "03/04/2025", "05-Mar-2025"], "date"),
    (["₹1,234.50", "INR 99.00", "Rs. 10.5", "1234.50"], "money"),
    (["ORD-10001", "ORD-10002", "ORD-10003"], "code"),
    (["1", "25", "7"], "int"),
    (["Harbour Traders", "Pune Mart"], "text"),
])
def test_value_profiling(values, expected):
    assert profile_column(values)["detected"] == expected


def test_status_profile_needs_small_alpha_vocabulary():
    vals = ["PAID", "Open", "INVOICED", "cancelled"] * 10
    assert profile_column(vals)["detected"] == "status"


def test_maps_all_generated_columns_correctly(legacy):
    spec = build_spec(legacy, OVERRIDES)
    expect = {
        "legacy_customers.csv": ("customers", {"CUST_NO": "code", "CUSTOMER_NM": "name", "CR_LMT_INR": "credit_limit"}),
        "legacy_products.csv": ("products", {"ITEM_CD": "sku", "ITEM_DESC": "name", "LIST_PRC": "unit_price"}),
        "legacy_orders.csv": ("orders", {"SO_NUMBER": "order_no", "CUST_NO": "customer_code", "ORD_DT": "order_date",
                                         "ORD_STATUS": "status", "ORD_AMT": "total", "PYMT_DT": "paid_date"}),
        "legacy_order_lines.csv": ("order_lines", {"SO_NUMBER": "order_no", "ITEM_CD": "sku", "QTY_ORD": "qty",
                                                    "UNIT_PRC": "unit_price"}),
    }
    for fname, (entity, cols) in expect.items():
        assert spec["files"][fname]["entity"] == entity
        assert column_map(spec, fname) == cols


def test_model_alone_maps_correctly_even_for_flagged_columns(legacy):
    """Without human overrides the model's own proposals are still right; they are just flagged, not trusted."""
    spec = build_spec(legacy, {})
    assert spec["needs_review"] == 3
    flagged = {(f, c): m["target"] for f, r in spec["files"].items() for c, m in r["columns"].items()
               if m["status"] == "needs_review"}
    assert flagged == {("legacy_products.csv", "ITEM_CD"): "sku", ("legacy_order_lines.csv", "ITEM_CD"): "sku",
                       ("legacy_orders.csv", "ORD_AMT"): "total"}
    assert all(m["confidence"] < 0.65 for r in spec["files"].values() for m in r["columns"].values()
               if m["status"] == "needs_review")


def test_migration_refuses_unreviewed_mapping(legacy, tmp_path):
    with pytest.raises(MappingError, match="needs review"):
        migrate(legacy, connect(str(tmp_path / "x.db")), tmp_path / "r.md", overrides={})


def test_migration_runs_through_mapping_spec_and_reconciles(legacy, tmp_path):
    s = migrate(legacy, connect(str(tmp_path / "x.db")), tmp_path / "r.md", overrides=OVERRIDES)
    assert (s["orders_loaded"], s["orders_rejected"], s["checks_passed"]) == (377, 26, 5)


def test_unseen_header_names_still_map(tmp_path):
    """Different naming conventions from another customer's system."""
    rows = [{"Client Id": f"C{i:03d}", "Client Name": f"Shop {i}", "Credit Limit (Rs)": f"{100000 + i}.00"} for i in range(1, 30)]
    res = propose({k: [r[k] for r in rows] for k in rows[0]})
    assert res["entity"] == "customers"
    assert {c: m["target"] for c, m in res["columns"].items()} == {
        "Client Id": "code", "Client Name": "name", "Credit Limit (Rs)": "credit_limit"}


def test_garbage_column_is_not_confidently_mapped():
    cols = {"X1": ["abc def", "ghi", "jkl mno"], "FLAG_77": ["Y", "N", "Y"]}
    res = propose(cols)
    assert all(m["status"] != "auto" for m in res["columns"].values())


def test_confidence_is_deterministic_and_bounded(legacy):
    a, b = build_spec(legacy, OVERRIDES), build_spec(legacy, OVERRIDES)
    assert a == b
    assert all(0 <= m["confidence"] <= 1 for r in a["files"].values() for m in r["columns"].values())


def test_unresolved_reports_missing_required_field():
    spec = {"files": {"legacy_x.csv": {"entity": "customers", "columns": {
        "A": {"target": "code", "status": "auto", "confidence": 0.9}}}}}
    assert any("customers.name" in p for p in unresolved(spec))


def test_llm_hook_is_skipped_without_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert llm_suggest("ORD_AMT", ["1.00"], "orders") is None


def test_llm_hook_only_suggests_never_applies(legacy):
    spec = build_spec(legacy, {}, llm_call=lambda prompt: "total")
    rec = spec["files"]["legacy_orders.csv"]["columns"]["ORD_AMT"]
    assert rec["llm_suggestion"] == "total" and rec["status"] == "needs_review"  # still needs a human
    assert llm_suggest("x", [], "orders", llm_call=lambda p: "not_a_field") is None
