"""Repeatability: a second customer with a different export layout runs through the same pipeline, unchanged."""
import json
from pathlib import Path

from app.db import connect, init_db
from scripts import generate_legacy, make_customer_b
from scripts.ai_field_mapper import build_spec, unresolved
from scripts.migrate_legacy import migrate

ROOT = Path(__file__).resolve().parent.parent


def _exports(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    generate_legacy.generate(a, seed=42)
    make_customer_b.main(a, b)
    return a, b


def test_unseen_headers_block_until_a_human_confirms(tmp_path):
    _, b = _exports(tmp_path)
    assert unresolved(build_spec(b, {})), "low-confidence columns must need review, not be guessed"


def test_customer_b_reconciles_exactly_like_customer_a(tmp_path):
    a, b = _exports(tmp_path)
    overrides = json.loads((ROOT / "customers" / "customer_b" / "overrides.json").read_text())
    assert unresolved(build_spec(b, overrides)) == []
    results = {}
    for name, folder, ov in (("a", a, json.loads((ROOT / "config" / "mapping_overrides.json").read_text())),
                             ("b", b, overrides)):
        conn = connect(str(tmp_path / f"{name}.db"))
        init_db(conn)
        results[name] = migrate(folder, conn, tmp_path / f"{name}.md", build_spec(folder, ov))
        conn.close()
    for key in ("orders_loaded", "orders_rejected", "checks_passed", "checks_total", "legacy_total_paise",
                "migrated_total_paise"):
        assert results["a"][key] == results["b"][key], key
    assert results["b"]["checks_passed"] == results["b"]["checks_total"]


def test_customer_b_uses_its_own_payment_terms_with_identical_reconciliation(tmp_path):
    """Per-customer rules change due dates, never the reconciliation: same loaded rows and ₹ totals as customer A."""
    from app.config import load_customer_rules
    a, b = _exports(tmp_path)
    overrides = json.loads((ROOT / "customers" / "customer_b" / "overrides.json").read_text())
    rules = load_customer_rules(ROOT / "customers" / "customer_b" / "customer_rules.json")
    ca, cb = connect(str(tmp_path / "a.db")), connect(str(tmp_path / "b.db"))
    for c in (ca, cb):
        init_db(c)
    ra = migrate(a, ca, tmp_path / "a.md", build_spec(a, json.loads((ROOT / "config" / "mapping_overrides.json").read_text())))
    rb = migrate(b, cb, tmp_path / "b.md", build_spec(b, overrides), customer_rules=rules)
    assert (ra["orders_loaded"], ra["migrated_total_paise"]) == (rb["orders_loaded"], rb["migrated_total_paise"])
    terms = lambda c, code: c.execute("SELECT payment_terms_days FROM customers WHERE code=?", (code,)).fetchone()[0]  # noqa: E731
    assert (terms(ca, "C001"), terms(cb, "C001"), terms(cb, "C002")) == (30, 45, 60)
    assert cb.execute("SELECT credit_policy FROM customers WHERE code='C003'").fetchone()[0] == "monitor"
    assert cb.execute("""SELECT COUNT(*) FROM invoices i JOIN sales_orders o ON o.id=i.order_id JOIN customers c ON c.id=o.customer_id
                         WHERE julianday(i.due_date) - julianday(i.invoice_date) <> c.payment_terms_days""").fetchone()[0] == 0
