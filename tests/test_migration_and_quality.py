"""Migration, reconciliation, data-quality and report tests on the seeded legacy export."""
import json
from pathlib import Path

import pytest

from app.db import connect
ROOT = Path(__file__).resolve().parent.parent
from scripts.build_reports import run as run_reports
from scripts.dq_check import run_checks
from scripts.generate_legacy import generate
from scripts.migrate_legacy import migrate, parse_date, parse_money


@pytest.fixture(scope="module")
def migrated(tmp_path_factory):
    d = tmp_path_factory.mktemp("mig")
    generate(d / "legacy", seed=42)
    conn = connect(str(d / "m.db"))
    ov = json.loads((ROOT / "config" / "mapping_overrides.json").read_text())
    summary = migrate(d / "legacy", conn, d / "recon.md", overrides=ov)
    yield conn, summary, d
    conn.close()


@pytest.mark.parametrize("raw,expected", [
    ("1234.5", 123450), ("₹1,234.50", 123450), ("INR 12,345.00", 1234500), ("Rs. 99", 9900),
    ("TBD", None), ("", None), ("#VALUE!", None), ("-5.00", -500),
])
def test_parse_money(raw, expected):
    assert parse_money(raw) == expected


@pytest.mark.parametrize("raw,ok", [("2025-03-01", True), ("01/03/2025", True), ("01-Mar-2025", True),
                                    ("31/02/2025", False), ("", False), ("N/A", False)])
def test_parse_date(raw, ok):
    assert (parse_date(raw) is not None) == ok


def test_generator_is_deterministic(tmp_path):
    generate(tmp_path / "a", seed=42)
    generate(tmp_path / "b", seed=42)
    for f in (tmp_path / "a").iterdir():
        assert f.read_bytes() == (tmp_path / "b" / f.name).read_bytes()


def test_all_reconciliation_checks_pass(migrated):
    _, s, _ = migrated
    assert s["checks_passed"] == s["checks_total"] == 5
    assert s["legacy_total_paise"] == s["migrated_total_paise"] + s["rejected_total_paise"]


def test_every_injected_problem_is_caught(migrated):
    _, s, _ = migrated
    assert s["orders_exact_duplicates"] == 15
    reasons = s["reject_reasons"]
    for r in ["invalid ORDER_DATE", "unparseable ORDER_TOTAL", "unknown customer",
              "header/line total mismatch", "conflicting duplicate ORDER_NO"]:
        assert reasons[r] > 0, r


def test_report_written(migrated):
    _, _, d = migrated
    text = (d / "recon.md").read_text()
    assert "5/5 reconciliation checks passed" in text and "Unexplained difference | ₹0.00" in text


def test_data_quality_passes_after_migration(migrated):
    conn, _, _ = migrated
    assert all(r["failures"] == 0 for r in run_checks(conn))


def test_data_quality_detects_bad_rows(tmp_path):
    from app.db import init_db
    conn = connect(str(tmp_path / "bad.db"))
    init_db(conn)
    conn.execute("INSERT INTO customers(code,name) VALUES ('C1','A')")
    conn.execute("INSERT INTO sales_orders(order_no,customer_id,order_date,status,total_paise,created_by) VALUES ('X',1,'2026-01-01','paid',500,'t')")
    conn.commit()
    conn.execute("PRAGMA foreign_keys=OFF")  # simulate a bad bulk load that bypassed constraints
    conn.execute("INSERT INTO order_lines(order_id,product_id,qty,unit_price_paise,line_total_paise) VALUES (1,99,1,500,500)")
    conn.commit()
    failed = {r["check"] for r in run_checks(conn) if r["failures"]}
    assert {"FK: lines -> products", "invoiced/partially_paid/paid orders have an invoice"} <= failed


def test_reports_run_and_tie_out(migrated):
    conn, _, _ = migrated
    data = run_reports(conn, "2026-12-09")
    ageing_total = round(sum(r[2] for r in data["ar_ageing"][1]), 2)
    open_ar = data["dso"][1][0][0]
    assert ageing_total == open_ar  # two independent queries agree on open AR
    assert len(data["top_customers"][1]) == 10
    invoiced = sum(r[2] for r in data["revenue_by_month"][1])
    db_inv = conn.execute("SELECT SUM(amount_paise) FROM invoices").fetchone()[0] / 100
    assert round(invoiced, 2) == round(db_inv, 2)


def test_anomaly_flags_catch_an_injected_outlier(migrated):
    from scripts.dq_check import anomaly_flags
    conn, _, _ = migrated
    conn.execute("UPDATE sales_orders SET total_paise = total_paise * 400 WHERE order_no = (SELECT order_no FROM sales_orders LIMIT 1)")
    flags = anomaly_flags(conn)
    conn.rollback()
    assert any(f["total"] > 1_000_000 for f in flags)
