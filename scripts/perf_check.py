"""Performance check: how do the SQL reports behave as volume grows? Builds a throwaway database, loads N invoiced
orders in bulk, then times each report and shows the query plan (index use vs. full scan).
  python scripts/perf_check.py --orders 200000"""
import argparse
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.db import connect, init_db  # noqa: E402


def build(conn, n: int) -> None:
    conn.executemany("INSERT INTO customers(code,name,credit_limit_paise) VALUES (?,?,?)",
                     [(f"C{i:04d}", f"Cust {i}", 10**9) for i in range(500)])
    conn.executemany("INSERT INTO products(sku,name,unit_price_paise) VALUES (?,?,?)",
                     [(f"P{i}", f"Item {i}", 100000) for i in range(20)])
    conn.executemany(
        "INSERT INTO sales_orders(order_no,customer_id,order_date,status,total_paise,created_by) VALUES (?,?,?,?,?,?)",
        [(f"SO-{i:07d}", i % 500 + 1, f"2026-{i % 12 + 1:02d}-{i % 27 + 1:02d}", "invoiced", 100000 + i % 5000, "perf")
         for i in range(n)])
    conn.executemany(
        "INSERT INTO invoices(invoice_no,order_id,invoice_date,due_date,amount_paise) VALUES (?,?,?,?,?)",
        [(f"INV-{i}", i + 1, f"2026-{i % 12 + 1:02d}-{i % 27 + 1:02d}", f"2026-{i % 12 + 1:02d}-28", 100000 + i % 5000)
         for i in range(n)])
    conn.executemany("INSERT INTO payments(invoice_id,amount_paise,paid_at,external_ref) VALUES (?,?,?,?)",
                     [(i + 1, 50000, "2026-12-01", f"R{i}") for i in range(0, n, 3)])
    conn.commit()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--orders", type=int, default=200000)
    n = ap.parse_args().orders
    path = tempfile.mktemp(suffix=".db")
    conn = connect(path); init_db(conn)
    t = time.perf_counter(); build(conn, n); print(f"loaded {n:,} invoiced orders in {time.perf_counter() - t:.1f}s")
    for rpt in sorted((ROOT / "reports").glob("*.sql")):
        sql, params = rpt.read_text(), {"as_of": "2026-12-09"}
        t = time.perf_counter(); rows = conn.execute(sql, params).fetchall(); dt = time.perf_counter() - t
        plan = [r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + sql, params)]
        scans = [p for p in plan if p.startswith("SCAN") and "USING" not in p]
        print(f"{rpt.stem:18s} {dt * 1000:8.1f} ms  {len(rows):6d} rows  full scans: {len(scans)}")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
