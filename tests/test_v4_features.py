"""v4 features: per-customer payment terms / credit policy, partially_paid status, agent-ready API docs."""
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from app import workflow
from app.config import load_customer_rules, rules_for, validate_rules
from app.db import connect
from conftest import ADMIN, FIN, SALES, make_order

ROOT = Path(__file__).resolve().parent.parent


def _approve(client, order):
    return client.post(f"/orders/{order['id']}/approve", headers=FIN)


# ---------------- 1. per-customer payment terms and credit policy ----------------
def test_default_terms_are_30_days(client):
    r = _approve(client, make_order(client))
    inv = r.json()["invoice"]
    assert date.fromisoformat(inv["due_date"]) - date.fromisoformat(inv["invoice_date"]) == timedelta(days=30)
    c1 = next(c for c in client.get("/customers", headers=FIN).json() if c["code"] == "C1")
    assert (c1["payment_terms_days"], c1["credit_policy"]) == (30, "enforce")


def test_each_customer_gets_their_own_due_date(client):
    client.post("/customers", headers=ADMIN, json={"code": "NET60", "name": "Slow Payer", "credit_limit": 10000,
                                                   "payment_terms_days": 60})
    client.post("/customers", headers=ADMIN, json={"code": "NET0", "name": "Cash Buyer", "credit_limit": 10000,
                                                   "payment_terms_days": 0})
    due = {}
    for code in ("C1", "NET60", "NET0"):
        inv = _approve(client, make_order(client, customer=code)).json()["invoice"]
        due[code] = (date.fromisoformat(inv["due_date"]) - date.fromisoformat(inv["invoice_date"])).days
    assert due == {"C1": 30, "NET60": 60, "NET0": 0}


def test_admin_can_change_terms_and_it_applies_to_new_invoices_only(client, conn):
    first = _approve(client, make_order(client)).json()["invoice"]
    r = client.patch("/customers/c1/config", headers=ADMIN, json={"payment_terms_days": 45})
    assert r.status_code == 200 and r.json()["payment_terms_days"] == 45
    second = _approve(client, make_order(client)).json()["invoice"]
    days = lambda i: (date.fromisoformat(i["due_date"]) - date.fromisoformat(i["invoice_date"])).days  # noqa: E731
    assert (days(first), days(second)) == (30, 45)
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action LIKE 'config:%'").fetchone()[0] == 1
    assert client.patch("/customers/C1/config", headers=SALES, json={"payment_terms_days": 5}).status_code == 403
    assert client.patch("/customers/C1/config", headers=ADMIN, json={}).status_code == 422
    assert client.patch("/customers/NOPE/config", headers=ADMIN, json={"credit_policy": "monitor"}).status_code == 404


@pytest.mark.parametrize("payload", [{"payment_terms_days": -1}, {"payment_terms_days": 400}, {"credit_policy": "ignore"}])
def test_invalid_customer_rules_are_rejected(client, payload):
    body = {"code": "BAD", "name": "Bad", "credit_limit": 1, **payload}
    assert client.post("/customers", headers=ADMIN, json=body).status_code == 422


def test_credit_policy_monitor_allows_but_leaves_an_audit_trail(client, conn):
    client.post("/customers", headers=ADMIN, json={"code": "MON", "name": "Monitored", "credit_limit": 1000,
                                                   "credit_policy": "monitor"})
    over = make_order(client, qty=2, customer="MON")           # 2 x 1000 > limit 1000
    assert _approve(client, over).status_code == 200
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='credit_limit_exceeded_allowed_by_policy'").fetchone()[0] == 1
    client.post("/customers", headers=ADMIN, json={"code": "ENF", "name": "Enforced", "credit_limit": 1000})
    assert _approve(client, make_order(client, qty=2, customer="ENF")).status_code == 422   # same order, default policy


def test_customer_rules_file_precedence_and_validation(tmp_path):
    cfg = {"defaults": {"payment_terms_days": 45}, "customers": {"C9": {"payment_terms_days": 60, "credit_policy": "monitor"}}}
    assert rules_for(cfg, "c1") == {"payment_terms_days": 45, "credit_policy": "enforce"}
    assert rules_for(cfg, "c9") == {"payment_terms_days": 60, "credit_policy": "monitor"}
    assert rules_for(None, "C1") == {"payment_terms_days": 30, "credit_policy": "enforce"}
    assert load_customer_rules(tmp_path / "missing.json") == {}
    for bad in ({"payment_terms_days": "30"}, {"payment_terms_days": 999}, {"credit_policy": "x"}, {"colour": "red"}):
        with pytest.raises(ValueError):
            validate_rules(bad)
    (tmp_path / "r.json").write_text(json.dumps({"defaults": {"payment_terms_days": -5}}))
    with pytest.raises(ValueError):
        load_customer_rules(tmp_path / "r.json")


def test_shipped_rule_files_are_valid():
    for f in (ROOT / "config" / "customer_rules.json", ROOT / "customers" / "customer_b" / "customer_rules.json"):
        assert isinstance(load_customer_rules(f), dict) and load_customer_rules(f)["defaults"]


def test_migration_applies_customer_rules_to_customers_and_invoice_due_dates(tmp_path):
    from scripts import generate_legacy
    from scripts.ai_field_mapper import build_spec
    from scripts.migrate_legacy import migrate
    legacy = tmp_path / "l"
    generate_legacy.generate(legacy, seed=42)
    ov = json.loads((ROOT / "config" / "mapping_overrides.json").read_text())
    rules = {"defaults": {"payment_terms_days": 45}, "customers": {"C001": {"payment_terms_days": 90, "credit_policy": "monitor"}}}
    conn = connect(str(tmp_path / "m.db"))
    s = migrate(legacy, conn, tmp_path / "r.md", build_spec(legacy, ov), customer_rules=rules)
    assert s["checks_passed"] == s["checks_total"]
    assert conn.execute("SELECT payment_terms_days, credit_policy FROM customers WHERE code='C001'").fetchone()[:] == (90, "monitor")
    assert conn.execute("SELECT payment_terms_days FROM customers WHERE code='C002'").fetchone()[0] == 45
    bad = conn.execute("""SELECT COUNT(*) FROM invoices i JOIN sales_orders o ON o.id=i.order_id JOIN customers c ON c.id=o.customer_id
                          WHERE julianday(i.due_date) - julianday(i.invoice_date) <> c.payment_terms_days""").fetchone()[0]
    assert bad == 0 and conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] > 0


def test_db_created_by_v3_is_upgraded_in_place(tmp_path):
    from app.db import init_db
    conn = connect(str(tmp_path / "old.db"))
    conn.execute("CREATE TABLE customers (id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, name TEXT NOT NULL,"
                 " credit_limit_paise INTEGER NOT NULL DEFAULT 0, source TEXT NOT NULL DEFAULT 'app')")
    conn.execute("INSERT INTO customers(code, name) VALUES ('OLD','Old Co')")
    conn.commit()
    init_db(conn)
    assert conn.execute("SELECT payment_terms_days, credit_policy FROM customers").fetchone()[:] == (30, "enforce")


# ---------------- 3. partially_paid ----------------
def _pay(client, inv, amount, ref):
    return client.post("/payments", headers=FIN, json={"invoice_no": inv["invoice_no"], "amount": amount,
                                                       "external_ref": ref, "paid_at": "2026-12-09"})


def test_partial_then_full_payment_walks_the_state_machine(client, conn):
    o = make_order(client)                                     # 2 x 1000 = 2000
    inv = _approve(client, o).json()["invoice"]
    status = lambda: client.get(f"/orders/{o['id']}", headers=FIN).json()["status"]  # noqa: E731
    assert status() == "invoiced"
    assert _pay(client, inv, 500, "a").json()["invoice_status"] == "partially_paid"
    assert status() == "partially_paid"
    assert _pay(client, inv, 500, "b").json()["invoice_status"] == "partially_paid"   # stays partially_paid
    assert status() == "partially_paid"
    view = client.get(f"/orders/{o['id']}", headers=FIN).json()["invoice"]
    assert (view["amount"], view["paid"]) == (2000, 1000)
    assert _pay(client, inv, 1000, "c").json()["invoice_status"] == "paid"
    assert status() == "paid"
    actions = [r[0] for r in conn.execute("SELECT action FROM audit_log WHERE entity='sales_order' ORDER BY id")]
    assert "invoiced->partially_paid" in actions and "partially_paid->paid" in actions
    assert actions.count("invoiced->partially_paid") == 1      # only the first partial payment transitions
    assert conn.execute("SELECT COUNT(*) FROM webhook_outbox WHERE event_type='invoice.paid'").fetchone()[0] == 1


def test_one_payment_for_the_full_amount_skips_straight_to_paid(client):
    o = make_order(client)
    inv = _approve(client, o).json()["invoice"]
    assert _pay(client, inv, 2000, "full").json()["invoice_status"] == "paid"
    assert client.get(f"/orders/{o['id']}", headers=FIN).json()["status"] == "paid"


def test_partially_paid_still_counts_as_open_receivable(client, conn):
    o = make_order(client)                                     # limit 10000 -> 2000 invoiced
    inv = _approve(client, o).json()["invoice"]
    _pay(client, inv, 500, "p")
    cust = conn.execute("SELECT id FROM customers WHERE code='C1'").fetchone()[0]
    assert workflow.open_ar_paise(conn, cust) == 150000       # only the unpaid 1500 remains
    ageing = client.get("/reports/ar_ageing?as_of=2026-12-09", headers=FIN).json()
    assert round(sum(r["balance_inr"] for r in ageing), 2) == 1500.0


def test_cannot_cancel_or_reapprove_a_partially_paid_order(client):
    o = make_order(client)
    inv = _approve(client, o).json()["invoice"]
    _pay(client, inv, 100, "x")
    assert client.post(f"/orders/{o['id']}/cancel", headers=SALES).status_code == 409
    assert _approve(client, o).status_code == 409


def test_state_machine_table_and_database_constraint(conn):
    assert workflow.TRANSITIONS["invoiced"] == {"partially_paid", "paid"}
    assert workflow.TRANSITIONS["partially_paid"] == {"paid"}
    assert workflow.TRANSITIONS["paid"] == set() and workflow.TRANSITIONS["cancelled"] == set()
    conn.execute("INSERT INTO customers(code,name) VALUES ('Z','Z')")
    conn.execute("INSERT INTO sales_orders(order_no,customer_id,order_date,status,created_by) VALUES ('S1',1,'2026-01-01','partially_paid','t')")
    with pytest.raises(Exception):
        conn.execute("INSERT INTO sales_orders(order_no,customer_id,order_date,status,created_by) VALUES ('S2',1,'2026-01-01','half_paid','t')")


def test_readme_state_diagram_lists_partially_paid():
    readme = (ROOT / "README.md").read_text()
    assert "invoiced --> partially_paid" in readme and "partially_paid --> paid" in readme


def test_dq_check_flags_inconsistent_partial_status(conn):
    from scripts.dq_check import run_checks
    conn.execute("INSERT INTO customers(code,name) VALUES ('Z','Z')")
    conn.execute("INSERT INTO sales_orders(order_no,customer_id,order_date,status,total_paise,created_by) VALUES ('S1',1,'2026-01-01','partially_paid',1000,'t')")
    conn.execute("INSERT INTO invoices(invoice_no,order_id,invoice_date,due_date,amount_paise) VALUES ('INV-S1',1,'2026-01-01','2026-01-31',1000)")
    conn.commit()   # partially_paid with no payments at all: inconsistent
    failed = {r["check"] for r in run_checks(conn) if r["failures"]}
    assert "paid orders fully paid, partially_paid orders partly paid" in failed


# ---------------- 4. agent-ready API ----------------
def test_openapi_export_is_in_sync_with_the_app():
    from app.main import app
    committed = json.loads((ROOT / "docs" / "openapi.json").read_text())
    assert committed == json.loads(json.dumps(app.openapi())), "run: python scripts/export_agent_docs.py"


def test_agent_tools_match_the_openapi_spec():
    spec = json.loads((ROOT / "docs" / "openapi.json").read_text())
    tools = json.loads((ROOT / "docs" / "agent_tools.json").read_text())["tools"]
    assert [t["function"]["name"] for t in tools] == ["create_order", "approve_order", "record_payment", "get_ar_ageing"]
    for t in tools:
        http, fn = t["http"], t["function"]
        op = spec["paths"][http["path"]][http["method"].lower()]
        params = fn["parameters"]
        assert params["type"] == "object" and fn["description"]
        assert set(params["required"]) <= set(params["properties"])
        body = op.get("requestBody")
        if body:
            ref = body["content"]["application/json"]["schema"]["$ref"].split("/")[-1]
            schema = spec["components"]["schemas"][ref]
            assert set(params["properties"]) <= set(schema["properties"]), fn["name"]
            assert set(schema.get("required", [])) <= set(params["required"]), fn["name"]
        else:   # path / query parameters
            declared = {p["name"] for p in op.get("parameters", [])} - set(http.get("fixed", {}))
            assert set(params["properties"]) <= declared, fn["name"]


def test_record_payment_endpoint_rules(client):
    inv = _approve(client, make_order(client)).json()["invoice"]
    body = {"invoice_no": inv["invoice_no"], "amount": 100, "external_ref": "api-1", "paid_at": "2026-12-09"}
    assert client.post("/payments", json=body).status_code == 401
    assert client.post("/payments", headers=SALES, json=body).status_code == 403
    assert client.post("/payments", headers=FIN, json=body).status_code == 200
    assert client.post("/payments", headers=FIN, json=body).json()["duplicate"] is True
    assert client.post("/payments", headers=FIN, json={**body, "external_ref": "api-2", "amount": 99999}).status_code == 422
    assert client.post("/payments", headers=FIN, json={**body, "invoice_no": "INV-NOPE", "external_ref": "n"}).status_code == 404
