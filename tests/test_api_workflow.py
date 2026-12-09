"""Functional tests: workflow state machine, automation, credit check, RBAC."""
import pytest

from conftest import ADMIN, FIN, SALES, make_order


def test_health(client):
    h = client.get("/health").json()
    assert h["status"] == "ok" and h["database"] == "ok" and h["dead_letters"] == 0


def test_create_order_prices_from_master_data(client):
    o = make_order(client, qty=3)
    assert o["status"] == "draft" and o["total"] == 3000.0
    assert o["lines"][0]["unit_price"] == 1000.0


def test_approve_auto_invoices_and_queues_event(client, conn):
    o = make_order(client)
    r = client.post(f"/orders/{o['id']}/approve", headers=FIN)
    assert r.status_code == 200
    body = r.json()
    assert body["order"]["status"] == "invoiced"
    assert body["invoice"]["invoice_no"] == f"INV-{o['order_no']}"
    assert body["invoice"]["amount"] == 2000.0
    ev = conn.execute("SELECT event_type, status FROM webhook_outbox").fetchall()
    assert [tuple(e) for e in ev] == [("invoice.created", "pending")]


def test_credit_limit_blocks_approval(client):
    o = make_order(client, qty=11)  # 11,000 > 10,000 limit
    r = client.post(f"/orders/{o['id']}/approve", headers=FIN)
    assert r.status_code == 422 and "credit limit" in r.json()["detail"]
    assert client.get(f"/orders/{o['id']}", headers=FIN).json()["status"] == "draft"


def test_credit_check_counts_open_receivables(client):
    first = make_order(client, qty=6)
    assert client.post(f"/orders/{first['id']}/approve", headers=FIN).status_code == 200
    second = make_order(client, qty=5)  # 6,000 open + 5,000 > 10,000
    assert client.post(f"/orders/{second['id']}/approve", headers=FIN).status_code == 422


def test_cannot_approve_twice(client):
    o = make_order(client)
    client.post(f"/orders/{o['id']}/approve", headers=FIN)
    assert client.post(f"/orders/{o['id']}/approve", headers=FIN).status_code == 409


def test_cancel_draft_then_cannot_approve(client):
    o = make_order(client)
    assert client.post(f"/orders/{o['id']}/cancel", headers=SALES).json()["status"] == "cancelled"
    assert client.post(f"/orders/{o['id']}/approve", headers=FIN).status_code == 409


def test_cannot_cancel_invoiced_order(client):
    o = make_order(client)
    client.post(f"/orders/{o['id']}/approve", headers=FIN)
    assert client.post(f"/orders/{o['id']}/cancel", headers=SALES).status_code == 409


@pytest.mark.parametrize("method,path,headers,expected", [
    ("post", "/orders/{id}/approve", SALES, 403),     # sales cannot approve
    ("post", "/orders/{id}/cancel", FIN, 403),        # finance cannot cancel
    ("get", "/orders/{id}", {}, 401),                 # no key
    ("get", "/orders/{id}", {"X-API-Key": "nope"}, 401),
    ("get", "/reports/ar_ageing", SALES, 403),        # sales cannot see finance reports
])
def test_rbac(client, method, path, headers, expected):
    o = make_order(client)
    r = getattr(client, method)(path.format(id=o["id"]), headers=headers)
    assert r.status_code == expected


def test_only_admin_configures_master_data(client):
    r = client.post("/customers", headers=SALES, json={"code": "C2", "name": "X", "credit_limit": 1})
    assert r.status_code == 403
    assert client.post("/customers", headers=ADMIN, json={"code": "C1", "name": "dup", "credit_limit": 1}).status_code == 409


def test_validation_rejects_bad_orders(client):
    assert client.post("/orders", headers=SALES, json={"customer_code": "C1", "lines": []}).status_code == 422
    assert client.post("/orders", headers=SALES, json={"customer_code": "C1", "lines": [{"sku": "P1", "qty": 0}]}).status_code == 422
    assert client.post("/orders", headers=SALES, json={"customer_code": "NOPE", "lines": [{"sku": "P1", "qty": 1}]}).status_code == 422
    assert client.post("/orders", headers=SALES, json={"customer_code": "C1", "lines": [{"sku": "ZZ", "qty": 1}]}).status_code == 422


def test_audit_log_records_transitions(client, conn):
    o = make_order(client)
    client.post(f"/orders/{o['id']}/approve", headers=FIN)
    actions = [r[0] for r in conn.execute("SELECT action FROM audit_log WHERE entity='sales_order' ORDER BY id")]
    assert actions == ["create", "draft->approved", "approved->invoiced"]
