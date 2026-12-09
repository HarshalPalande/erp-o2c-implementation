"""ETL: clean the legacy export, load it into the ERP schema, and prove it with a reconciliation report.

Control-total rule: every de-duplicated legacy order is either loaded or rejected with a reason, and
  legacy header total (parseable rows) == migrated total + rejected total   (to the paisa).
The migrated total is re-read from the database, not taken from the ETL's own counters."""
import argparse
import csv
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.db import connect, init_db  # noqa: E402
from app.logging_util import get_logger, log  # noqa: E402

logger = get_logger("erp.migration")
DATE_FORMATS = ["%Y-%m-%d", "%d/%m/%Y", "%d-%b-%Y"]
STATUS_MAP = {"open": "draft", "invoiced": "invoiced", "paid": "paid", "cancelled": "cancelled"}
PAYMENT_TERMS = 30


def parse_date(raw: str) -> date | None:
    raw = (raw or "").strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            pass
    return None


def parse_money(raw: str) -> int | None:
    """'₹1,234.50' / 'INR 1,234.5' / 'Rs. 1234.50' / '1234.5' -> 123450 paise; junk -> None."""
    s = re.sub(r"(₹|INR|Rs\.?|,|\s)", "", (raw or ""), flags=re.I)
    if not re.fullmatch(r"-?\d+(\.\d{1,2})?", s):
        return None
    whole, _, frac = s.partition(".")
    sign = -1 if whole.startswith("-") else 1
    return sign * (abs(int(whole)) * 100 + int((frac + "00")[:2]))


def read_csv(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def fmt_inr(paise: int) -> str:
    return f"₹{paise / 100:,.2f}"


def migrate(legacy_dir: Path, conn, report_path: Path | None = None) -> dict:
    init_db(conn)
    rej_orders: list[tuple[str, str, int | None]] = []   # (order_no, reason, header_paise)
    rej_lines: list[tuple[str, str]] = []
    rej_customers: list[tuple[str, str]] = []

    # ---- customers ----
    cust_raw = read_csv(legacy_dir / "legacy_customers.csv")
    cust_ids, cust_dupes = {}, 0
    for r in cust_raw:
        code, name = r["CUST_CODE"].strip().upper(), r["CUST_NAME"].strip()
        limit = parse_money(r["CREDIT_LIMIT"])
        if code in cust_ids:
            cust_dupes += 1
            continue
        if not name or limit is None or limit < 0:
            rej_customers.append((code, "missing name" if not name else "bad credit limit"))
            continue
        cur = conn.execute("INSERT INTO customers(code, name, credit_limit_paise, source) VALUES (?,?,?, 'legacy')",
                           (code, name.title(), limit))
        cust_ids[code] = cur.lastrowid

    # ---- products ----
    prod_raw = read_csv(legacy_dir / "legacy_products.csv")
    prod_ids = {}
    for r in prod_raw:
        sku, price = r["SKU"].strip().upper(), parse_money(r["LIST_PRICE"])
        if sku in prod_ids or price is None:
            continue
        cur = conn.execute("INSERT INTO products(sku, name, unit_price_paise) VALUES (?,?,?)",
                           (sku, r["DESCRIPTION"].strip(), price))
        prod_ids[sku] = cur.lastrowid

    # ---- orders: exact duplicates, then conflicting duplicates ----
    orders_raw = read_csv(legacy_dir / "legacy_orders.csv")
    seen_rows, orders, exact_dupes = set(), [], 0
    for r in orders_raw:
        key = tuple(r.values())
        if key in seen_rows:
            exact_dupes += 1
            continue
        seen_rows.add(key)
        orders.append(r)
    by_no = defaultdict(list)
    for r in orders:
        by_no[r["ORDER_NO"].strip()].append(r)
    legacy_header_total = sum(p for r in orders if (p := parse_money(r["ORDER_TOTAL"])) is not None)
    unparseable_amounts = sum(1 for r in orders if parse_money(r["ORDER_TOTAL"]) is None)

    # ---- lines ----
    lines_raw = read_csv(legacy_dir / "legacy_order_lines.csv")
    lines_by_order, seen_lines, line_dupes = defaultdict(list), set(), 0
    for r in lines_raw:
        key = tuple(r.values())
        if key in seen_lines:
            line_dupes += 1
            continue
        seen_lines.add(key)
        no, sku = r["ORDER_NO"].strip(), r["SKU"].strip().upper()
        if no not in by_no:
            rej_lines.append((no, "orphan line (order not in export)"))
            continue
        try:
            qty = int(r["QTY"])
        except ValueError:
            qty = 0
        price = parse_money(r["UNIT_PRICE"])
        if sku not in prod_ids:
            rej_lines.append((no, f"unknown SKU {sku}"))
        elif qty <= 0:
            rej_lines.append((no, "non-positive quantity"))
        elif price is None or price < 0:
            rej_lines.append((no, "bad unit price"))
        else:
            lines_by_order[no].append((prod_ids[sku], qty, price, qty * price))

    # ---- validate + load orders ----
    loaded, loaded_lines, invoices, payments = 0, 0, 0, 0
    for no, rows in by_no.items():
        header = parse_money(rows[0]["ORDER_TOTAL"])
        if len(rows) > 1:
            for r in rows:
                rej_orders.append((no, "conflicting duplicate ORDER_NO", parse_money(r["ORDER_TOTAL"])))
            continue
        r = rows[0]
        d = parse_date(r["ORDER_DATE"])
        status = STATUS_MAP.get(r["STATUS"].strip().lower())
        lines = lines_by_order.get(no, [])
        line_sum = sum(x[3] for x in lines)
        reason = None
        if header is None:
            reason = "unparseable ORDER_TOTAL"
        elif header < 0:
            reason = "negative ORDER_TOTAL"
        elif d is None:
            reason = f"invalid ORDER_DATE '{r['ORDER_DATE']}'"
        elif r["CUST_CODE"].strip().upper() not in cust_ids:
            reason = f"unknown customer {r['CUST_CODE'].strip()}"
        elif status is None:
            reason = f"unknown status '{r['STATUS']}'"
        elif not lines:
            reason = "no valid lines"
        elif line_sum != header:
            reason = f"header/line total mismatch (diff {fmt_inr(header - line_sum)})"
        if reason:
            rej_orders.append((no, reason, header))
            continue
        cur = conn.execute(
            "INSERT INTO sales_orders(order_no, customer_id, order_date, status, total_paise, created_by, source)"
            " VALUES (?,?,?,?,?, 'migration', 'legacy')",
            (no, cust_ids[r["CUST_CODE"].strip().upper()], d.isoformat(), status, header))
        oid = cur.lastrowid
        conn.executemany("INSERT INTO order_lines(order_id, product_id, qty, unit_price_paise, line_total_paise)"
                         " VALUES (?,?,?,?,?)", [(oid, *x) for x in lines])
        loaded += 1
        loaded_lines += len(lines)
        if status in ("invoiced", "paid"):
            inv = conn.execute("INSERT INTO invoices(invoice_no, order_id, invoice_date, due_date, amount_paise)"
                               " VALUES (?,?,?,?,?)", (f"INV-{no}", oid, d.isoformat(),
                                                       (d + timedelta(days=PAYMENT_TERMS)).isoformat(), header))
            invoices += 1
            if status == "paid":
                paid_at = parse_date(r["PAID_DATE"]) or d
                conn.execute("INSERT INTO payments(invoice_id, amount_paise, paid_at, external_ref) VALUES (?,?,?,?)",
                             (inv.lastrowid, header, paid_at.isoformat(), f"LEGACY-{no}"))
                payments += 1
    conn.commit()

    # ---- reconciliation (DB side re-read) ----
    db_orders, db_total = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(total_paise),0) FROM sales_orders WHERE source='legacy'").fetchone()
    db_lines = conn.execute("SELECT COUNT(*) FROM order_lines l JOIN sales_orders o ON o.id=l.order_id"
                            " WHERE o.source='legacy'").fetchone()[0]
    db_line_total = conn.execute("SELECT COALESCE(SUM(line_total_paise),0) FROM order_lines l JOIN sales_orders o"
                                 " ON o.id=l.order_id WHERE o.source='legacy'").fetchone()[0]
    rejected_total = sum(h for _, _, h in rej_orders if h is not None)
    lines_of_rejected = sum(len(lines_by_order.get(no, [])) for no in {o for o, _, _ in rej_orders})

    checks = [
        ("Order rows: read = exact duplicates + loaded + rejected",
         len(orders_raw) == exact_dupes + db_orders + len(rej_orders),
         f"{len(orders_raw)} = {exact_dupes} + {db_orders} + {len(rej_orders)}"),
        ("Amount: legacy header total = migrated + rejected (parseable rows)",
         legacy_header_total == db_total + rejected_total,
         f"{fmt_inr(legacy_header_total)} = {fmt_inr(db_total)} + {fmt_inr(rejected_total)}"),
        ("Migrated order totals = sum of migrated lines", db_total == db_line_total,
         f"{fmt_inr(db_total)} = {fmt_inr(db_line_total)}"),
        ("Line rows: read = duplicates + loaded + rejected + lines of rejected orders",
         len(lines_raw) == line_dupes + db_lines + len(rej_lines) + lines_of_rejected,
         f"{len(lines_raw)} = {line_dupes} + {db_lines} + {len(rej_lines)} + {lines_of_rejected}"),
        ("Customers: read = duplicates + loaded + rejected",
         len(cust_raw) == cust_dupes + len(cust_ids) + len(rej_customers),
         f"{len(cust_raw)} = {cust_dupes} + {len(cust_ids)} + {len(rej_customers)}"),
    ]
    summary = {
        "orders_read": len(orders_raw), "orders_exact_duplicates": exact_dupes, "orders_loaded": db_orders,
        "orders_rejected": len(rej_orders), "lines_read": len(lines_raw), "lines_loaded": db_lines,
        "lines_rejected": len(rej_lines), "line_duplicates": line_dupes,
        "customers_loaded": len(cust_ids), "products_loaded": len(prod_ids),
        "invoices_created": invoices, "payments_created": payments,
        "legacy_total_paise": legacy_header_total, "migrated_total_paise": db_total,
        "rejected_total_paise": rejected_total, "unparseable_amounts": unparseable_amounts,
        "checks_passed": sum(ok for _, ok, _ in checks), "checks_total": len(checks),
        "reject_reasons": Counter(reason.split(" (")[0].split(" '")[0] if not reason.startswith("unknown customer")
                                  else "unknown customer" for _, reason, _ in rej_orders),
    }
    log(logger, "migration_complete", **{k: v for k, v in summary.items() if k != "reject_reasons"})

    if report_path:
        md = ["# Legacy migration reconciliation report", "",
              f"Source: `{legacy_dir.relative_to(ROOT) if legacy_dir.is_relative_to(ROOT) else legacy_dir}` "
              f"(seeded synthetic export). Generated by `scripts/migrate_legacy.py`.", "",
              f"**Result: {summary['checks_passed']}/{summary['checks_total']} reconciliation checks passed.**", "",
              "## Control totals", "", "| Check | Result | Numbers |", "|---|---|---|"]
        md += [f"| {name} | {'PASS' if ok else 'FAIL'} | {nums} |" for name, ok, nums in checks]
        md += ["", "## Volumes", "", "| Entity | Read | Duplicates removed | Loaded | Rejected |", "|---|---|---|---|---|",
               f"| Customers | {len(cust_raw)} | {cust_dupes} | {len(cust_ids)} | {len(rej_customers)} |",
               f"| Products | {len(prod_raw)} | 0 | {len(prod_ids)} | 0 |",
               f"| Orders | {len(orders_raw)} | {exact_dupes} | {db_orders} | {len(rej_orders)} |",
               f"| Order lines | {len(lines_raw)} | {line_dupes} | {db_lines} | {len(rej_lines)} (+{lines_of_rejected} on rejected orders) |",
               "", f"Invoices created: {invoices} · Payments created: {payments} · "
               f"Orders with unparseable amount (excluded from header total): {unparseable_amounts}", "",
               "## Amounts", "", "| Measure | Amount |", "|---|---|",
               f"| Legacy header total (de-duplicated, parseable) | {fmt_inr(legacy_header_total)} |",
               f"| Migrated total (re-read from DB) | {fmt_inr(db_total)} |",
               f"| Rejected total | {fmt_inr(rejected_total)} |",
               f"| Unexplained difference | {fmt_inr(legacy_header_total - db_total - rejected_total)} |",
               "", "## Rejected orders by reason", "", "| Reason | Count |", "|---|---|"]
        md += [f"| {k} | {v} |" for k, v in summary["reject_reasons"].most_common()]
        md += ["", "## Rejected order rows (for the customer to fix at source)", "",
               "| Order | Reason | Header amount |", "|---|---|---|"]
        md += [f"| {o} | {r} | {fmt_inr(h) if h is not None else 'n/a'} |" for o, r, h in sorted(rej_orders)]
        md += ["", "## Rejected line rows", "", "| Order | Reason |", "|---|---|"]
        md += [f"| {o} | {r} |" for o, r in sorted(rej_lines)]
        md += ["", "## Rejected customers", "", "| Code | Reason |", "|---|---|"]
        md += [f"| {c} | {r} |" for c, r in rej_customers]
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text("\n".join(md) + "\n", encoding="utf-8")
    summary["checks"] = checks
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--legacy", default=str(ROOT / "data" / "legacy"))
    ap.add_argument("--db", default=None)
    ap.add_argument("--report", default=str(ROOT / "reports" / "reconciliation.md"))
    a = ap.parse_args()
    s = migrate(Path(a.legacy), connect(a.db), Path(a.report))
    print(f"orders loaded {s['orders_loaded']}/{s['orders_read']}, rejected {s['orders_rejected']}, "
          f"checks {s['checks_passed']}/{s['checks_total']}")
    sys.exit(0 if s["checks_passed"] == s["checks_total"] else 1)
