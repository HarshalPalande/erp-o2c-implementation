"""Integration tests: outbound webhook signing/retries/dead letters, inbound payment webhook."""
import json

from app.integrations import (build_request, deliver, dispatch_pending, inbound_secret, outbound_secret,
                              replay_dead_letters, sign, signed_headers, verify)
from conftest import FIN, make_order


def _invoice(client):
    o = make_order(client)
    return o, client.post(f"/orders/{o['id']}/approve", headers=FIN).json()["invoice"]


def _signed(body: dict):
    raw = json.dumps(body).encode()
    return raw, {**signed_headers(inbound_secret(), raw), "Content-Type": "application/json"}


def test_signature_roundtrip():
    h = signed_headers(b"k", b"body")
    assert verify(b"k", b"body", h["X-Signature"], h["X-Timestamp"])
    h2 = signed_headers(b"other", b"body")
    assert not verify(b"k", b"body", h2["X-Signature"], h2["X-Timestamp"])
    assert not verify(b"k", b"body", None, h["X-Timestamp"])
    assert not verify(b"k", b"body", h["X-Signature"], None)


def test_outbound_request_is_signed_with_idempotency_key(client, conn):
    _invoice(client)
    row = conn.execute("SELECT * FROM webhook_outbox").fetchone()
    body, headers = build_request(row)
    assert headers["Idempotency-Key"] == row["idempotency_key"]
    assert verify(outbound_secret(), body, headers["X-Signature"], headers["X-Timestamp"])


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
        expected = ["partially_paid", "paid"][i]
        assert r["invoice_status"] == expected
        assert client.get(f"/orders/{o['id']}", headers=FIN).json()["status"] == expected


def test_payment_webhook_rejects_bad_signature_and_overpayment(client):
    _, inv = _invoice(client)
    raw, hdr = _signed({"invoice_no": inv["invoice_no"], "amount": inv["amount"], "external_ref": "x", "paid_at": "2026-12-09"})
    assert client.post("/webhooks/payments", content=raw, headers={"X-Signature": "sha256=bad", "X-Timestamp": "1"}).status_code == 401
    tampered = raw.replace(b'"x"', b'"y"')
    assert client.post("/webhooks/payments", content=tampered, headers=hdr).status_code == 401
    raw2, hdr2 = _signed({"invoice_no": inv["invoice_no"], "amount": inv["amount"] + 1, "external_ref": "z", "paid_at": "2026-12-09"})
    assert client.post("/webhooks/payments", content=raw2, headers=hdr2).status_code == 422
    raw3, hdr3 = _signed({"invoice_no": "INV-NOPE", "amount": 1, "external_ref": "w", "paid_at": "2026-12-09"})
    assert client.post("/webhooks/payments", content=raw3, headers=hdr3).status_code == 404


# ---- timestamped signatures: valid / stale / tampered / replayed ----
def _pay_body(inv, ref, amount=None):
    return json.dumps({"invoice_no": inv["invoice_no"], "amount": amount or inv["amount"], "external_ref": ref,
                       "paid_at": "2026-12-09"}).encode()


def test_inbound_valid_timestamp_is_accepted(client):
    _, inv = _invoice(client)
    raw = _pay_body(inv, "ts_ok")
    hdr = signed_headers(inbound_secret(), raw)
    assert client.post("/webhooks/payments", content=raw, headers=hdr).status_code == 200


def test_inbound_stale_request_is_rejected_even_with_a_valid_signature(client, conn):
    import time
    _, inv = _invoice(client)
    raw = _pay_body(inv, "ts_old")
    for skew in (-301, 301):   # too old, and too far in the future
        hdr = signed_headers(inbound_secret(), raw, now=time.time() + skew)
        r = client.post("/webhooks/payments", content=raw, headers=hdr)
        assert r.status_code == 401 and "stale timestamp" in r.text
    assert conn.execute("SELECT COUNT(*) FROM payments").fetchone()[0] == 0
    ok = signed_headers(inbound_secret(), raw, now=time.time() - 290)   # inside the +-300s window
    assert client.post("/webhooks/payments", content=raw, headers=ok).status_code == 200


def test_inbound_tampered_body_or_timestamp_is_rejected(client):
    import time
    _, inv = _invoice(client)
    raw = _pay_body(inv, "ts_t")
    hdr = signed_headers(inbound_secret(), raw)
    tampered_body = _pay_body(inv, "ts_t", amount=inv["amount"] - 1)
    assert client.post("/webhooks/payments", content=tampered_body, headers=hdr).status_code == 401
    # an attacker refreshing the timestamp of an old captured request cannot, because the timestamp is signed
    old = signed_headers(inbound_secret(), raw, now=time.time() - 3600)
    refreshed = {"X-Signature": old["X-Signature"], "X-Timestamp": str(int(time.time()))}
    r = client.post("/webhooks/payments", content=raw, headers=refreshed)
    assert r.status_code == 401 and "bad signature" in r.text


def test_inbound_missing_or_malformed_timestamp_is_rejected(client):
    _, inv = _invoice(client)
    raw = _pay_body(inv, "ts_m")
    sig = signed_headers(inbound_secret(), raw)["X-Signature"]
    assert "missing timestamp" in client.post("/webhooks/payments", content=raw, headers={"X-Signature": sig}).text
    r = client.post("/webhooks/payments", content=raw, headers={"X-Signature": sig, "X-Timestamp": "yesterday"})
    assert r.status_code == 401 and "bad timestamp" in r.text


def test_old_unstamped_signature_form_no_longer_accepted(client):
    _, inv = _invoice(client)
    raw = _pay_body(inv, "ts_legacy")
    assert client.post("/webhooks/payments", content=raw, headers={"X-Signature": sign(inbound_secret(), raw)}).status_code == 401


def test_outbound_request_carries_a_fresh_signed_timestamp(client, conn):
    import time
    _invoice(client)
    row = conn.execute("SELECT * FROM webhook_outbox").fetchone()
    body, headers = build_request(row)
    assert abs(int(headers["X-Timestamp"]) - time.time()) < 5
    assert verify(outbound_secret(), body, headers["X-Signature"], headers["X-Timestamp"])
    stale = str(int(time.time()) - 400)
    assert not verify(outbound_secret(), body, sign(outbound_secret(), body, stale), stale)  # receiver rejects stale
    assert not verify(outbound_secret(), body, headers["X-Signature"], stale)                 # timestamp is covered


def test_each_retry_is_restamped(client, conn):
    _invoice(client)
    stamps = []
    def send(body, headers):
        stamps.append(headers["X-Timestamp"])
        return 503
    row = conn.execute("SELECT * FROM webhook_outbox").fetchone()
    now = [1_800_000_000]
    import app.integrations as integ
    real_time = integ.time.time
    integ.time.time = lambda: now[0]
    try:
        deliver(conn, row, send, max_attempts=3, sleep=lambda s: now.__setitem__(0, now[0] + 100))
    finally:
        integ.time.time = real_time
    assert stamps == ["1800000000", "1800000100", "1800000200"]


def test_mock_accounting_rejects_stale_outbound(client, conn):
    import time
    _invoice(client)
    row = conn.execute("SELECT * FROM webhook_outbox").fetchone()
    body, headers = build_request(row)
    old = signed_headers(outbound_secret(), body, now=time.time() - 1000)
    r = client.post("/mock/accounting/events", content=body, headers={**headers, **old})
    assert r.status_code == 401 and "stale" in r.text
