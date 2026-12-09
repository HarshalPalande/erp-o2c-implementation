"""Observability endpoints and the three incident scenarios documented in docs/runbook.md."""
import csv
import json
from pathlib import Path

import pytest

from app.db import connect
from app.integrations import dispatch_pending, inbound_secret, replay_dead_letters, signed_headers, verify
from conftest import ADMIN, FIN, SALES, make_order
from scripts.generate_legacy import generate
from scripts.migrate_legacy import MappingError, migrate

ROOT = Path(__file__).resolve().parent.parent
OVERRIDES = json.loads((ROOT / "config" / "mapping_overrides.json").read_text())


def _invoice(client):
    o = make_order(client)
    return client.post(f"/orders/{o['id']}/approve", headers=FIN).json()["invoice"]


def test_metrics_requires_privileged_role(client):
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", headers=SALES).status_code == 403
    assert client.get("/metrics", headers=FIN).status_code == 200


def test_metrics_counts_webhooks_retries_and_dead_letters(client, conn):
    _invoice(client)
    _invoice(client)
    calls = {"n": 0}

    def send(body, headers):  # first event: one 503 then ok; second event: always 503 -> dead
        calls["n"] += 1
        if calls["n"] == 1:
            return 503
        if calls["n"] == 2:
            return 200
        return 503
    dispatch_pending(conn, send, max_attempts=2, base_delay=0, sleep=lambda s: None)
    m = client.get("/metrics", headers=FIN).json()
    assert m["webhooks"]["delivered"] == 1 and m["webhooks"]["dead"] == 1
    assert m["webhooks"]["dead_letters_total"] == 1 and m["webhooks"]["retries"] == 2
    assert m["orders_by_status"] == {"invoiced": 2}
    assert m["open_ar_inr"] == 4000.0
    assert client.get("/health").json()["status"] == "degraded"  # dead letter present


def test_metrics_report_last_migration(client, conn, tmp_path):
    assert client.get("/metrics", headers=ADMIN).json()["last_migration"] is None
    generate(tmp_path / "l", seed=42)
    migrate(tmp_path / "l", conn, tmp_path / "r.md", overrides=OVERRIDES)
    last = client.get("/metrics", headers=ADMIN).json()["last_migration"]
    assert (last["orders_loaded"], last["orders_rejected"], last["checks_passed"]) == (377, 26, 5)


# --- Incident 1: invoices stop arriving in accounting (receiver rotated its secret) ---
def test_incident_1_secret_mismatch_dead_letters_then_replay(client, conn):
    _invoice(client)
    receiver_secret = b"rotated-secret"

    def receiver(body, headers):
        return 200 if verify(receiver_secret, body, headers["X-Signature"], headers["X-Timestamp"]) else 401
    assert dispatch_pending(conn, receiver, sleep=lambda s: None) == {"delivered": 0, "dead": 1}
    err = conn.execute("SELECT error, attempts FROM dead_letters").fetchone()
    assert err[:] == ("HTTP 401", 1)  # 401 is not retried: root cause is config, not the network
    import os
    os.environ["ERP_OUTBOUND_SECRET"] = receiver_secret.decode()  # the fix: align the shared secret
    try:
        assert replay_dead_letters(conn) == 1
        assert dispatch_pending(conn, receiver, sleep=lambda s: None) == {"delivered": 1, "dead": 0}
    finally:
        del os.environ["ERP_OUTBOUND_SECRET"]


# --- Incident 2: payment notifications rejected after the gateway rotates its signing secret ---
def test_incident_2_rotated_gateway_secret(client, monkeypatch):
    inv = _invoice(client)
    raw = json.dumps({"invoice_no": inv["invoice_no"], "amount": inv["amount"], "external_ref": "p1",
                      "paid_at": "2026-12-09"}).encode()
    new_secret = b"gateway-new-secret"
    hdr = {**signed_headers(new_secret, raw), "Content-Type": "application/json"}
    assert client.post("/webhooks/payments", content=raw, headers=hdr).status_code == 401   # symptom
    monkeypatch.setenv("ERP_INBOUND_SECRET", new_secret.decode())                           # fix
    assert inbound_secret() == new_secret
    assert client.post("/webhooks/payments", content=raw, headers=hdr).json()["invoice_status"] == "paid"


# --- Incident 3: a legacy export arrives with an unknown column name (format drift) ---
def test_incident_3_header_drift_blocks_migration_instead_of_loading_wrong_data(tmp_path):
    legacy = tmp_path / "legacy"
    generate(legacy, seed=42)
    p = legacy / "legacy_orders.csv"
    rows = list(csv.reader(open(p, newline="", encoding="utf-8")))
    rows[0] = [("FLD_X7" if h == "ORD_AMT" else h) for h in rows[0]]
    csv.writer(open(p, "w", newline="", encoding="utf-8")).writerows(rows)
    with pytest.raises(MappingError) as e:
        migrate(legacy, connect(str(tmp_path / "d.db")), tmp_path / "r.md", overrides=OVERRIDES)
    assert "FLD_X7" in str(e.value) or "orders.total" in str(e.value)
