"""End-to-end UAT-style walkthrough against the real API (in-process), printing each step.
Order -> credit check -> approve (auto-invoice) -> outbound webhook with retries -> signed payment webhook -> paid."""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from fastapi.testclient import TestClient  # noqa: E402

from app.db import connect  # noqa: E402
from app.integrations import dispatch_pending, inbound_secret, sign  # noqa: E402
from app.main import app  # noqa: E402

SALES, FIN = {"X-API-Key": "sales-demo-key"}, {"X-API-Key": "finance-demo-key"}


def main() -> int:
    c = TestClient(app)
    conn = connect(os.environ.get("ERP_DB"))
    ok = True

    def step(name, cond, detail=""):
        nonlocal ok
        ok &= bool(cond)
        print(f"[{'PASS' if cond else 'FAIL'}] {name} {detail}")

    order = c.post("/orders", headers=SALES, json={"customer_code": "C001", "lines": [{"sku": "P-1001", "qty": 2}]}).json()
    step("sales creates draft order", order["status"] == "draft", f"{order['order_no']} total ₹{order['total']:,.2f}")
    r = c.post(f"/orders/{order['id']}/approve", headers=SALES)
    step("sales cannot approve (RBAC)", r.status_code == 403)
    r = c.post(f"/orders/{order['id']}/approve", headers=FIN)
    inv = r.json()["invoice"]
    step("finance approves -> auto-invoiced", r.status_code == 200 and r.json()["order"]["status"] == "invoiced", inv["invoice_no"])
    big = c.post("/orders", headers=SALES, json={"customer_code": "C001", "lines": [{"sku": "P-1001", "qty": 5000}]}).json()
    r = c.post(f"/orders/{big['id']}/approve", headers=FIN)
    step("credit limit blocks big order", r.status_code == 422, r.json().get("detail", ""))

    app.state.mock_fail_next = 2   # accounting system is down for the first two attempts
    send = lambda body, headers: c.post("/mock/accounting/events", content=body, headers=headers).status_code  # noqa: E731
    res = dispatch_pending(conn, send, base_delay=0.01)
    row = conn.execute("SELECT attempts, status FROM webhook_outbox WHERE idempotency_key LIKE 'invoice.created:%' ORDER BY id DESC LIMIT 1").fetchone()
    step("outbound webhook retried then delivered", res["dead"] == 0 and row["status"] == "delivered", f"attempts={row['attempts']}")

    body = json.dumps({"invoice_no": inv["invoice_no"], "amount": inv["amount"], "external_ref": "pay_demo_001",
                       "paid_at": inv["invoice_date"]}).encode()
    r = c.post("/webhooks/payments", content=body, headers={"X-Signature": "sha256=forged"})
    step("forged payment webhook rejected", r.status_code == 401)
    hdr = {"X-Signature": sign(inbound_secret(), body), "Content-Type": "application/json"}
    r = c.post("/webhooks/payments", content=body, headers=hdr)
    step("signed payment webhook marks invoice paid", r.status_code == 200 and r.json()["invoice_status"] == "paid")
    r = c.post("/webhooks/payments", content=body, headers=hdr)
    step("replayed payment webhook is idempotent", r.json().get("duplicate") is True)
    final = c.get(f"/orders/{order['id']}", headers=SALES).json()
    step("order ends in 'paid'", final["status"] == "paid")
    dispatch_pending(conn, send, base_delay=0.01)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
