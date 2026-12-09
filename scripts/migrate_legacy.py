"""ETL: clean the legacy export, load it into the ERP schema, and prove it with a reconciliation report.

Control-total rule: every de-duplicated legacy order is either loaded or rejected with a reason, and
  legacy header total (parseable rows) == migrated total + rejected total   (to the paisa).
The migrated total is re-read from the database, not taken from the ETL's own counters."""
import argparse
import csv
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.config import load_customer_rules, rules_for  # noqa: E402
from app.db import connect, init_db  # noqa: E402
from app.logging_util import get_logger, log  # noqa: E402
from scripts.ai_field_mapper import build_spec, column_map, unresolved  # noqa: E402

logger = get_logger("erp.migration")
DATE_FORMATS = ["%Y-%m-%d", "%d/%m/%Y", "%d-%b-%Y"]
STATUS_MAP = {"open": "draft", "invoiced": "invoiced", "paid": "paid", "cancelled": "cancelled"}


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


class MappingError(Exception):
    """The mapping spec has columns that nobody has confirmed yet."""


def read_csv(path: Path, spec: dict) -> list[dict]:
    """Read a legacy CSV and rename its headers to target field names using the confirmed mapping spec."""
    cmap = column_map(spec, path.name)
    with open(path, newline="", encoding="utf-8") as f:
        return [{cmap[k]: v for k, v in row.items() if k in cmap} for row in csv.DictReader(f)]


def fmt_inr(paise: int) -> str:
    return f"₹{paise / 100:,.2f}"


def migrate(legacy_dir: Path, conn, report_path: Path | None = None, spec: dict | None = None,
            overrides: dict | None = None, customer_rules: dict | None = None) -> dict:
    """spec: confirmed mapping spec from scripts/ai_field_mapper.py (built on the fly if not given).
    customer_rules: per-customer payment terms / credit policy (see app/config.py); default 30 days / enforce."""
    init_db(conn)
    spec = spec or build_spec(legacy_dir, overrides)
    problems = unresolved(spec)
    if problems:
        raise MappingError("; ".join(problems))
    rej_orders: list[tuple[str, str, int | None]] = []   # (order_no, reason, header_paise)
    rej_lines: list[tuple[str, str]] = []
    rej_customers: list[tuple[str, str]] = []

    # ---- customers ----
    cust_raw = read_csv(legacy_dir / "legacy_customers.csv", spec)
    cust_ids, cust_dupes, terms_days = {}, 0, {}
    for r in cust_raw:
        code, name = r["code"].strip().upper(), r["name"].strip()
        limit = parse_money(r["credit_limit"])
        if code in cust_ids:
            cust_dupes += 1
            continue
        if not name or limit is None or limit < 0:
            rej_customers.append((code, "missing name" if not name else "bad credit limit"))
            continue
        rules = rules_for(customer_rules, code)
        cur = conn.execute("INSERT INTO customers(code, name, credit_limit_paise, source, payment_terms_days, credit_policy)"
                           " VALUES (?,?,?, 'legacy', ?, ?)",
                           (code, name.title(), limit, rules["payment_terms_days"], rules["credit_policy"]))
        cust_ids[code] = cur.lastrowid
        terms_days[code] = rules["payment_terms_days"]

    # ---- products ----
    prod_raw = read_csv(legacy_dir / "legacy_products.csv", spec)
    prod_ids = {}
    for r in prod_raw:
        sku, price = r["sku"].strip().upper(), parse_money(r["unit_price"])
        if sku in prod_ids or price is None:
            continue
        cur = conn.execute("INSERT INTO products(sku, name, unit_price_paise) VALUES (?,?,?)",
                           (sku, r["name"].strip(), price))
        prod_ids[sku] = cur.lastrowid

    # ---- orders: exact duplicates, then conflicting duplicates ----
    orders_raw = read_csv(legacy_dir / "legacy_orders.csv", spec)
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
        by_no[r["order_no"].strip()].append(r)
    legacy_header_total = sum(p for r in orders if (p := parse_money(r["total"])) is not None)
    unparseable_amounts = sum(1 for r in orders if parse_money(r["total"]) is None)

    # ---- lines ----
    lines_raw = read_csv(legacy_dir / "legacy_order_lines.csv", spec)
    lines_by_order, seen_lines, line_dupes = defaultdict(list), set(), 0
    for r in lines_raw:
        key = tuple(r.values())
        if key in seen_lines:
            line_dupes += 1
            continue
        seen_lines.add(key)
        no, sku = r["order_no"].strip(), r["sku"].strip().upper()
        if no not in by_no:
            rej_lines.append((no, "orphan line (order not in export)"))
            continue
        try:
            qty = int(r["qty"])
        except ValueError:
            qty = 0
        price = parse_money(r["unit_price"])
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
        header = parse_money(rows[0]["total"])
        if len(rows) > 1:
            for r in rows:
                rej_orders.append((no, "conflicting duplicate ORDER_NO", parse_money(r["total"])))
            continue
        r = rows[0]
        d = parse_date(r["order_date"])
        status = STATUS_MAP.get(r["status"].strip().lower())
        lines = lines_by_order.get(no, [])
        line_sum = sum(x[3] for x in lines)
        reason = None
        if header is None:
            reason = "unparseable ORDER_TOTAL"
        elif header < 0:
            reason = "negative ORDER_TOTAL"
        elif d is None:
            reason = f"invalid ORDER_DATE '{r['order_date']}'"
        elif r["customer_code"].strip().upper() not in cust_ids:
            reason = f"unknown customer {r['customer_code'].strip()}"
        elif status is None:
            reason = f"unknown status '{r['status']}'"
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
            (no, cust_ids[r["customer_code"].strip().upper()], d.isoformat(), status, header))
        oid = cur.lastrowid
        conn.executemany("INSERT INTO order_lines(order_id, product_id, qty, unit_price_paise, line_total_paise)"
                         " VALUES (?,?,?,?,?)", [(oid, *x) for x in lines])
        loaded += 1
        loaded_lines += len(lines)
        if status in ("invoiced", "paid"):
            inv = conn.execute("INSERT INTO invoices(invoice_no, order_id, invoice_date, due_date, amount_paise)"
                               " VALUES (?,?,?,?,?)", (f"INV-{no}", oid, d.isoformat(),
                                                       (d + timedelta(days=terms_days[r["customer_code"].strip().upper()])).isoformat(), header))
            invoices += 1
            if status == "paid":
                paid_at = parse_date(r["paid_date"]) or d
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
        "rejected_orders": [{"order_no": o, "reason": r, "header_total_paise": h} for o, r, h in sorted(rej_orders)],
        "rejected_lines": [{"order_no": o, "reason": r} for o, r in sorted(rej_lines)],
        "rejected_customers": [{"code": c, "reason": r} for c, r in rej_customers],
        "reject_reasons": Counter(reason.split(" (")[0].split(" '")[0] if not reason.startswith("unknown customer")
                                  else "unknown customer" for _, reason, _ in rej_orders),
    }
    conn.execute(
        "INSERT INTO migration_runs(orders_read, orders_loaded, orders_rejected, checks_passed, checks_total,"
        " legacy_total_paise, migrated_total_paise, mapping_needs_review) VALUES (?,?,?,?,?,?,?,?)",
        (summary["orders_read"], summary["orders_loaded"], summary["orders_rejected"], summary["checks_passed"],
         summary["checks_total"], summary["legacy_total_paise"], summary["migrated_total_paise"],
         spec.get("needs_review", 0)))
    conn.commit()
    log(logger, "migration_complete", **{k: v for k, v in summary.items() if k not in ("reject_reasons", "rejected_orders", "rejected_lines", "rejected_customers")})

    if report_path:
        md = ["# Legacy migration reconciliation report", "",
              f"Source: `{legacy_dir.relative_to(ROOT) if legacy_dir.is_relative_to(ROOT) else legacy_dir}` "
              f"(seeded synthetic export), columns mapped via `reports/mapping_spec.json` "
              f"({spec.get('needs_review', 0) + spec.get('reviewed', 0)} low-confidence columns flagged, {spec.get('reviewed', 0)} confirmed by a reviewer before load). Generated by `scripts/migrate_legacy.py`.", "",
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
    ap.add_argument("--mapping", default=str(ROOT / "reports" / "mapping_spec.json"),
                    help="mapping spec from scripts/ai_field_mapper.py (built in-process if the file is missing)")
    ap.add_argument("--overrides", default=str(ROOT / "config" / "mapping_overrides.json"))
    ap.add_argument("--customer-rules", default=str(ROOT / "config" / "customer_rules.json"),
                    help="per-customer payment terms / credit policy (missing file -> 30 days, enforce)")
    a = ap.parse_args()
    if Path(a.mapping).exists():
        spec = json.loads(Path(a.mapping).read_text())
    else:
        ov = json.loads(Path(a.overrides).read_text()) if Path(a.overrides).exists() else {}
        spec = build_spec(Path(a.legacy), ov)
    try:
        s = migrate(Path(a.legacy), connect(a.db), Path(a.report), spec,
                    customer_rules=load_customer_rules(a.customer_rules))
    except MappingError as exc:
        print(f"MIGRATION BLOCKED: mapping needs human review: {exc}")
        sys.exit(2)
    print(f"orders loaded {s['orders_loaded']}/{s['orders_read']}, rejected {s['orders_rejected']}, "
          f"checks {s['checks_passed']}/{s['checks_total']}")
    sys.exit(0 if s["checks_passed"] == s["checks_total"] else 1)
