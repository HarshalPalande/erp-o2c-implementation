"""Build everything the Streamlit demo shows, in-process, inside a throwaway directory:
generate legacy export -> (customer B layout) -> map fields -> migrate + reconcile -> data quality -> SQL reports.
Also seeds a small sandbox database for the interactive order-workflow tab.
Nothing is written outside `workdir`, and nothing needs a network or an API key."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import load_customer_rules  # noqa: E402
from app.db import connect, init_db  # noqa: E402
from scripts import generate_legacy, make_customer_b  # noqa: E402
from scripts.ai_field_mapper import build_spec, unresolved  # noqa: E402
from scripts.dq_check import anomaly_flags, run_checks  # noqa: E402
from scripts.migrate_legacy import migrate  # noqa: E402

AS_OF = "2026-12-09"  # the synthetic data is dated around this day; fixed so the numbers match the README
REPORTS = ("revenue_by_month", "ar_ageing", "top_customers", "dso")
SETUPS = {
    "A": {"label": "Customer A (CUST_NO / ORD_AMT style headers)", "overrides": ROOT / "config" / "mapping_overrides.json",
          "rules": ROOT / "config" / "customer_rules.json"},
    "B": {"label": "Customer B (Party Code / Net Value style headers)", "overrides": ROOT / "customers" / "customer_b" / "overrides.json",
          "rules": ROOT / "customers" / "customer_b" / "customer_rules.json"},
}


def run_reports(conn, as_of: str = AS_OF) -> dict:
    out = {}
    for name in REPORTS:
        cur = conn.execute((ROOT / "reports" / f"{name}.sql").read_text(), {"as_of": as_of})
        cols = [d[0] for d in cur.description]
        out[name] = [dict(zip(cols, row)) for row in cur.fetchall()]
    return out


def build_datasets(workdir: Path) -> dict:
    workdir.mkdir(parents=True, exist_ok=True)
    legacy = {"A": workdir / "legacy_a", "B": workdir / "legacy_b"}
    generate_legacy.generate(legacy["A"], seed=42)
    make_customer_b.main(legacy["A"], legacy["B"])
    result = {}
    for key, setup in SETUPS.items():
        overrides = json.loads(setup["overrides"].read_text())
        spec = build_spec(legacy[key], overrides)
        db_file = workdir / f"customer_{key.lower()}.db"
        conn = connect(str(db_file))
        summary = migrate(legacy[key], conn, workdir / f"reconciliation_{key}.md", spec,
                          customer_rules=load_customer_rules(setup["rules"]))
        conn.close()
        c2 = connect(str(db_file))
        dq, anomalies = run_checks(c2), anomaly_flags(connect(str(db_file)))
        c3 = connect(str(db_file))
        reports = run_reports(c3)
        orders_by_status = {r[0]: r[1] for r in c3.execute("SELECT status, COUNT(*) FROM sales_orders GROUP BY status")}
        rules_view = [dict(r) for r in c3.execute(
            "SELECT payment_terms_days, credit_policy, COUNT(*) AS customers FROM customers"
            " GROUP BY payment_terms_days, credit_policy ORDER BY payment_terms_days")]
        for c in (c2, c3):
            c.close()
        result[key] = {
            "label": setup["label"], "db": str(db_file), "spec": spec, "summary": summary, "dq": dq,
            "anomalies": anomalies, "reports": reports, "orders_by_status": orders_by_status,
            "terms": rules_view, "overrides": overrides,
            "blocked_without_review": unresolved(build_spec(legacy[key], {})),
            "report_md": (workdir / f"reconciliation_{key}.md").read_text(encoding="utf-8"),
        }
    return result


def new_sandbox(path: str) -> None:
    """A tiny database for the interactive tab: three buyers with different rules, three products."""
    conn = connect(path)
    init_db(conn)
    conn.executemany(
        "INSERT INTO customers(code, name, credit_limit_paise, payment_terms_days, credit_policy) VALUES (?,?,?,?,?)",
        [("DEMO", "Demo Traders (limit ₹10,000, net 30, enforce)", 1_000_000, 30, "enforce"),
         ("SLOW", "Slow-Pay Stores (limit ₹10,000, net 60, enforce)", 1_000_000, 60, "enforce"),
         ("MONI", "Monitored Mart (limit ₹10,000, net 45, monitor only)", 1_000_000, 45, "monitor")])
    conn.executemany("INSERT INTO products(sku, name, unit_price_paise) VALUES (?,?,?)",
                     [("RICE", "Rice 25kg", 120_000), ("OIL", "Cooking oil 15L", 250_000), ("TEA", "Tea 1kg", 45_000)])
    conn.commit()
    conn.close()
