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
    ("invoiced/partially_paid/paid orders have an invoice", "SELECT COUNT(*) FROM sales_orders o LEFT JOIN invoices i ON i.order_id=o.id WHERE o.status IN ('invoiced','partially_paid','paid') AND i.id IS NULL"),
    ("draft/cancelled orders have no invoice", "SELECT COUNT(*) FROM sales_orders o JOIN invoices i ON i.order_id=o.id WHERE o.status IN ('draft','approved','cancelled')"),
    ("paid orders fully paid, partially_paid orders partly paid", "SELECT COUNT(*) FROM sales_orders o JOIN invoices i ON i.order_id=o.id WHERE (o.status='paid' AND i.amount_paise <> (SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE invoice_id=i.id)) OR (o.status='partially_paid' AND (SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE invoice_id=i.id) NOT BETWEEN 1 AND i.amount_paise - 1)"),
    ("no overpayments", "SELECT COUNT(*) FROM invoices i WHERE (SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE invoice_id=i.id) > i.amount_paise"),
    ("payment not before invoice", "SELECT COUNT(*) FROM payments p JOIN invoices i ON i.id=p.invoice_id WHERE p.paid_at < i.invoice_date"),
]


def anomaly_flags(conn, z_cut: float = 3.0) -> list[dict]:
    """Statistical anomaly flags on order totals: |z| > z_cut OR outside Tukey fences (1.5 x IQR) after a
    log transform (order values are right-skewed). Flags are warnings for human review, not failures."""
    import math
    import statistics
    rows = conn.execute("SELECT o.order_no, c.code, o.total_paise FROM sales_orders o JOIN customers c ON c.id=o.customer_id"
                        " WHERE o.total_paise > 0").fetchall()
    if len(rows) < 8:
        return []
    logs = [math.log(r[2]) for r in rows]
    mean, sd = statistics.fmean(logs), statistics.pstdev(logs) or 1.0
    q1, _, q3 = statistics.quantiles(logs, n=4)
    lo, hi = q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1)
    out = []
    for (no, cust, paise), lg in zip(rows, logs):
        z = (lg - mean) / sd
        if abs(z) > z_cut or lg < lo or lg > hi:
            out.append({"order_no": no, "customer": cust, "total": paise / 100, "z_score": round(z, 2),
                        "reason": "z-score" if abs(z) > z_cut else "IQR fence"})
    return out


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
    anomalies = anomaly_flags(connect(a.db))
    if a.json:
        print(json.dumps({"passed": len(results) - len(failed), "total": len(results), "results": results,
                          "anomaly_flags": anomalies}, indent=2))
    else:
        for r in results:
            print(f"[{'PASS' if not r['failures'] else 'FAIL'}] {r['check']}" + (f"  ({r['failures']} rows)" if r["failures"] else ""))
        print(f"\n{len(results) - len(failed)}/{len(results)} data-quality checks passed")
        print(f"{len(anomalies)} statistical anomaly flag(s) on order totals (z-score / IQR, for review, not failures)")
        for an in anomalies[:5]:
            print(f"  FLAG {an['order_no']} {an['customer']} total {an['total']:,.2f} z={an['z_score']} ({an['reason']})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
