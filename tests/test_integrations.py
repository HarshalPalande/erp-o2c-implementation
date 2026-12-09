"""Integration tests: outbound webhook signing/retries/dead letters, inbound payment webhook."""
import json

from app.integrations import (build_request, deliver, dispatch_pending, inbound_secret, outbound_secret,
                              replay_dead_letters, sign, verify)
from conftest import FIN, make_order


def _invoice(client):
    o = make_order(client)
    return o, client.post(f"/orders/{o['id']}/approve", headers=FIN).json()["invoice"]


def _signed(body: dict):
    raw = json.dumps(body).encode()
    return raw, {"X-Signature": sign(inbound_secret(), raw), "Content-Type": "application/json"}


def test_signature_roundtrip():
    assert verify(b"k", b"body", sign(b"k", b"body"))
    assert not verify(b"k", b"body", sign(b"other", b"body"))
    assert not verify(b"k", b"body", None)


def test_outbound_request_is_signed_with_idempotency_key(client, conn):
    _invoice(client)
    row = conn.execute("SELECT * FROM webhook_outbox").fetchone()
    body, headers = build_request(row)
    assert headers["Idempotency-Key"] == row["idempotency_key"]
    assert verify(outbound_secret(), body, headers["X-Signature"])


def test_retries_with_exponential_backoff_then_delivers(client, conn):
    _invoice(client)
    calls, sleeps = [], []
    def flaky(body, headers):
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError("timeout")
        return 200
    row = conn.execute("SELECT * FROM webhook_outbox").fetchone()
    assert deliver(conn, row, flaky, base_delay=1, sleep=sleeps.append)
    assert sleeps == [1, 2]
    assert conn.execute("SELECT status, attempts FROM webhook_outbox").fetchone()[:] == ("delivered", 3)


def test_exhausted_retries_go_to_dead_letter_and_can_be_replayed(client, conn):
    _invoice(client)
    sleeps = []
    res = dispatch_pending(conn, lambda b, h: 503, max_attempts=4, base_delay=0.5, sleep=sleeps.append)
    assert res == {"delivered": 0, "dead": 1}
    assert sleeps == [0.5, 1.0, 2.0]
    dl = conn.execute("SELECT error, attempts FROM dead_letters").fetchone()
    assert dl[:] == ("HTTP 503", 4)
    assert replay_dead_letters(conn) == 1
    assert dispatch_pending(conn, lambda b, h: 200) == {"delivered": 1, "dead": 0}


def test_non_retryable_4xx_is_not_retried(client, conn):
    _invoice(client)
    calls = []
    dispatch_pending(conn, lambda b, h: calls.append(1) or 400, sleep=lambda s: None)
    assert len(calls) == 1


def test_mock_accounting_end_to_end_dedupes(client, conn):
    from app.main import app
    _invoice(client)
    app.state.mock_fail_next = 1
    send = lambda b, h: client.post("/mock/accounting/events", content=b, headers=h).status_code  # noqa: E731
    assert dispatch_pending(conn, send, base_delay=0) == {"delivered": 1, "dead": 0}
    row = conn.execute("SELECT * FROM webhook_outbox").fetchone()
    body, headers = build_request(row)
    assert client.post("/mock/accounting/events", content=body, headers=headers).json()["status"] == "duplicate_ignored"
    assert len(app.state.mock_received) == 1


def test_payment_webhook_marks_paid_and_is_idempotent(client, conn):
    o, inv = _invoice(client)
    raw, hdr = _signed({"invoice_no": inv["invoice_no"], "amount": inv["amount"], "external_ref": "pay_1", "paid_at": "2026-12-09"})
    assert client.post("/webhooks/payments", content=raw, headers=hdr).json()["invoice_status"] == "paid"
    assert client.post("/webhooks/payments", content=raw, headers=hdr).json()["duplicate"] is True
    assert conn.execute("SELECT COUNT(*) FROM payments").fetchone()[0] == 1
    assert client.get(f"/orders/{o['id']}", headers=FIN).json()["status"] == "paid"


def test_partial_payments(client):
    o, inv = _invoice(client)
    for i in range(2):
        raw, hdr = _signed({"invoice_no": inv["invoice_no"], "amount": inv["amount"] / 2, "external_ref": f"p{i}", "paid_at": "2026-12-09"})
        r = client.post("/webhooks/payments", content=raw, headers=hdr).json()
    assert r["invoice_status"] == "paid"


def test_payment_webhook_rejects_bad_signature_and_overpayment(client):
    _, inv = _invoice(client)
    raw, hdr = _signed({"invoice_no": inv["invoice_no"], "amount": inv["amount"], "external_ref": "x", "paid_at": "2026-12-09"})
    assert client.post("/webhooks/payments", content=raw, headers={"X-Signature": "sha256=bad"}).status_code == 401
    tampered = raw.replace(b'"x"', b'"y"')
    assert client.post("/webhooks/payments", content=tampered, headers=hdr).status_code == 401
    raw2, hdr2 = _signed({"invoice_no": inv["invoice_no"], "amount": inv["amount"] + 1, "external_ref": "z", "paid_at": "2026-12-09"})
    assert client.post("/webhooks/payments", content=raw2, headers=hdr2).status_code == 422
    raw3, hdr3 = _signed({"invoice_no": "INV-NOPE", "amount": 1, "external_ref": "w", "paid_at": "2026-12-09"})
    assert client.post("/webhooks/payments", content=raw3, headers=hdr3).status_code == 404
