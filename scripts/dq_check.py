"""Data-quality checks CLI. Exit code 1 if any check fails (so it can gate a deployment).
Usage: python scripts/dq_check.py [--db path] [--json]"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.db import connect  # noqa: E402

# (name, SQL returning the number of offending rows)
CHECKS = [
    ("customers.name not null/blank", "SELECT COUNT(*) FROM customers WHERE name IS NULL OR TRIM(name)=''"),
    ("sales_orders.order_date valid ISO", "SELECT COUNT(*) FROM sales_orders WHERE date(order_date) IS NULL OR date(order_date) <> order_date"),
    ("FK: orders -> customers", "SELECT COUNT(*) FROM sales_orders o LEFT JOIN customers c ON c.id=o.customer_id WHERE c.id IS NULL"),
    ("FK: lines -> orders", "SELECT COUNT(*) FROM order_lines l LEFT JOIN sales_orders o ON o.id=l.order_id WHERE o.id IS NULL"),
    ("FK: lines -> products", "SELECT COUNT(*) FROM order_lines l LEFT JOIN products p ON p.id=l.product_id WHERE p.id IS NULL"),
    ("FK: invoices -> orders", "SELECT COUNT(*) FROM invoices i LEFT JOIN sales_orders o ON o.id=i.order_id WHERE o.id IS NULL"),
    ("FK: payments -> invoices", "SELECT COUNT(*) FROM payments p LEFT JOIN invoices i ON i.id=p.invoice_id WHERE i.id IS NULL"),
    ("no negative amounts", "SELECT (SELECT COUNT(*) FROM sales_orders WHERE total_paise<0)+(SELECT COUNT(*) FROM order_lines WHERE line_total_paise<0 OR qty<=0)+(SELECT COUNT(*) FROM invoices WHERE amount_paise<0)+(SELECT COUNT(*) FROM payments WHERE amount_paise<=0)"),
    ("order total = sum of lines", "SELECT COUNT(*) FROM sales_orders o WHERE o.total_paise <> (SELECT COALESCE(SUM(line_total_paise),0) FROM order_lines WHERE order_id=o.id)"),
    ("line total = qty x price", "SELECT COUNT(*) FROM order_lines WHERE line_total_paise <> qty*unit_price_paise"),
    ("invoice amount = order total", "SELECT COUNT(*) FROM invoices i JOIN sales_orders o ON o.id=i.order_id WHERE i.amount_paise<>o.total_paise"),
    ("invoiced/paid orders have an invoice", "SELECT COUNT(*) FROM sales_orders o LEFT JOIN invoices i ON i.order_id=o.id WHERE o.status IN ('invoiced','paid') AND i.id IS NULL"),
    ("draft/cancelled orders have no invoice", "SELECT COUNT(*) FROM sales_orders o JOIN invoices i ON i.order_id=o.id WHERE o.status IN ('draft','approved','cancelled')"),
    ("paid orders fully paid", "SELECT COUNT(*) FROM sales_orders o JOIN invoices i ON i.order_id=o.id WHERE o.status='paid' AND i.amount_paise <> (SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE invoice_id=i.id)"),
    ("no overpayments", "SELECT COUNT(*) FROM invoices i WHERE (SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE invoice_id=i.id) > i.amount_paise"),
    ("payment not before invoice", "SELECT COUNT(*) FROM payments p JOIN invoices i ON i.id=p.invoice_id WHERE p.paid_at < i.invoice_date"),
]


def run_checks(conn) -> list[dict]:
    conn.execute("PRAGMA foreign_keys=OFF")  # so FK checks can see bad rows if any were forced in
    return [{"check": name, "failures": conn.execute(sql).fetchone()[0]} for name, sql in CHECKS]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=None)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    results = run_checks(connect(a.db))
    failed = [r for r in results if r["failures"]]
    if a.json:
        print(json.dumps({"passed": len(results) - len(failed), "total": len(results), "results": results}, indent=2))
    else:
        for r in results:
            print(f"[{'PASS' if not r['failures'] else 'FAIL'}] {r['check']}" + (f"  ({r['failures']} rows)" if r["failures"] else ""))
        print(f"\n{len(results) - len(failed)}/{len(results)} data-quality checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
