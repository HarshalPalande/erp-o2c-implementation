"""Concurrency, production-config and dispatcher tests.
The first three reproduce a real defect found in review: the credit check ran before the write lock, so two
simultaneous approvals could both pass and push a customer over their limit."""
import hashlib
import hmac
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app import workflow
from app.config import assert_production_config, production_problems
from app.integrations import inbound_secret
from app.main import app
from conftest import ADMIN, FIN, SALES
from scripts.dispatcher import run_once


def _race(n, fn):
    barrier = threading.Barrier(n)

    def run(i):
        barrier.wait()
        return fn(i)
    with ThreadPoolExecutor(n) as pool:
        return list(pool.map(run, range(n)))


def _client_with_customer(db_path, limit=1000, price=600):
    app.state.mock_received, app.state.mock_fail_next = {}, 0
    c = TestClient(app)
    c.post("/customers", headers=ADMIN, json={"code": "CX", "name": "Race Co", "credit_limit": limit})
    c.post("/products", headers=ADMIN, json={"sku": "S1", "name": "Item", "unit_price": price})
    return c


@pytest.mark.parametrize("attempt", range(5))
def test_concurrent_approvals_cannot_exceed_credit_limit(db_path, attempt, monkeypatch):
    real = workflow.open_ar_paise

    def slow_read(conn, customer_id):  # widen the race window so an unlocked implementation fails every time
        value = real(conn, customer_id)
        time.sleep(0.05)
        return value
    monkeypatch.setattr(workflow, "open_ar_paise", slow_read)
    c = _client_with_customer(db_path)  # limit 1000, each order 600: at most ONE may be approved
    ids = [c.post("/orders", headers=SALES, json={"customer_code": "CX", "lines": [{"sku": "S1", "qty": 1}]}).json()["id"]
           for _ in range(3)]
    codes = _race(3, lambda i: c.post(f"/orders/{ids[i]}/approve", headers=FIN).status_code)
    assert sorted(codes) == [200, 422, 422], codes


def test_concurrent_order_creation_gets_unique_numbers(db_path):
    c = _client_with_customer(db_path)
    rs = _race(8, lambda i: c.post("/orders", headers=SALES, json={"customer_code": "CX", "lines": [{"sku": "S1", "qty": 1}]}))
    assert [r.status_code for r in rs] == [201] * 8
    assert len({r.json()["order_no"] for r in rs}) == 8


def _pay(c, inv, amount, ref):
    body = json.dumps({"invoice_no": inv, "amount": amount, "external_ref": ref, "paid_at": "2026-12-09"}).encode()
    sig = "sha256=" + hmac.new(inbound_secret(), body, hashlib.sha256).hexdigest()
    return c.post("/webhooks/payments", content=body, headers={"X-Signature": sig})


def test_concurrent_payments_cannot_overpay_an_invoice(db_path, monkeypatch):
    c = _client_with_customer(db_path, limit=100000, price=1000)
    o = c.post("/orders", headers=SALES, json={"customer_code": "CX", "lines": [{"sku": "S1", "qty": 1}]}).json()
    inv = c.post(f"/orders/{o['id']}/approve", headers=FIN).json()["invoice"]["invoice_no"]
    codes = _race(2, lambda i: _pay(c, inv, 600, f"ref-{i}").status_code)  # 600 + 600 > 1000
    assert sorted(codes) == [200, 422], codes


def test_production_refuses_demo_credentials():
    assert production_problems({}) != []
    with pytest.raises(RuntimeError, match="ERP_INBOUND_SECRET"):
        assert_production_config({"ERP_ENV": "production"})
    assert_production_config({})  # dev mode is allowed to use demo values
    safe = {"ERP_ENV": "production", **{k: "x-" + k for k in
            ("ERP_OUTBOUND_SECRET", "ERP_INBOUND_SECRET", "ERP_ADMIN_KEY", "ERP_SALES_KEY", "ERP_FINANCE_KEY")}}
    assert_production_config(safe)


def test_dispatcher_delivers_pending_events(db_path, conn):
    c = _client_with_customer(db_path, limit=100000, price=100)
    o = c.post("/orders", headers=SALES, json={"customer_code": "CX", "lines": [{"sku": "S1", "qty": 1}]}).json()
    c.post(f"/orders/{o['id']}/approve", headers=FIN)
    sent = []
    result = run_once(conn, lambda body, headers: sent.append(headers["Idempotency-Key"]) or 200)
    assert result == {"delivered": 1, "dead": 0} and len(sent) == 1
    assert run_once(conn, lambda b, h: 500) == {"delivered": 0, "dead": 0}  # nothing left pending
