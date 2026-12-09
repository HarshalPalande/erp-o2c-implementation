"""Outbound webhooks (outbox + HMAC signing + retries + dead letters) and inbound signature checks."""
import hashlib
import hmac
import json
import logging
import os
import sqlite3
import time
from typing import Callable

from .logging_util import get_logger, log

logger = get_logger("erp.integrations")

Sender = Callable[[bytes, dict], int]  # returns HTTP status code, may raise on network error


def outbound_secret() -> bytes:
    return os.environ.get("ERP_OUTBOUND_SECRET", "dev-outbound-secret").encode()


def inbound_secret() -> bytes:
    return os.environ.get("ERP_INBOUND_SECRET", "dev-inbound-secret").encode()


TOLERANCE_SECONDS = 300  # a signed request older (or newer) than this is rejected as stale / replayed


def sign(secret: bytes, body: bytes, timestamp: int | str | None = None) -> str:
    """HMAC-SHA256 over '<timestamp>.<body>' so the timestamp is covered by the signature
    (changing either one invalidates it). Without a timestamp it signs the bare body (legacy v1-v3 form)."""
    msg = body if timestamp is None else f"{timestamp}.".encode() + body
    return "sha256=" + hmac.new(secret, msg, hashlib.sha256).hexdigest()


def signed_headers(secret: bytes, body: bytes, now: float | None = None) -> dict:
    """Headers a sender must attach: X-Timestamp (unix seconds) and X-Signature over timestamp + body."""
    ts = int(time.time() if now is None else now)
    return {"X-Timestamp": str(ts), "X-Signature": sign(secret, body, ts)}


def check_signature(secret: bytes, body: bytes, signature: str | None, timestamp: str | None,
                    tolerance: int = TOLERANCE_SECONDS, now: float | None = None) -> str | None:
    """Return None if the request is acceptable, else the reason: 'missing signature', 'missing timestamp',
    'bad timestamp', 'stale timestamp' or 'bad signature'. The signature is checked first so an attacker
    learns nothing about the clock from an unsigned probe."""
    if not signature:
        return "missing signature"
    if not timestamp:
        return "missing timestamp"
    try:
        ts = int(timestamp)
    except ValueError:
        return "bad timestamp"
    if not hmac.compare_digest(sign(secret, body, ts), signature):
        return "bad signature"
    if abs((time.time() if now is None else now) - ts) > tolerance:
        return "stale timestamp"
    return None


def verify(secret: bytes, body: bytes, signature: str | None, timestamp: str | None,
           tolerance: int = TOLERANCE_SECONDS, now: float | None = None) -> bool:
    return check_signature(secret, body, signature, timestamp, tolerance, now) is None


def enqueue_event(conn: sqlite3.Connection, event_type: str, entity_id: int, payload: dict) -> str:
    """Write the event to the outbox in the same transaction as the business change.
    The idempotency key is deterministic, so re-running never creates a second event."""
    key = f"{event_type}:{entity_id}"
    conn.execute(
        "INSERT OR IGNORE INTO webhook_outbox(event_type, payload, idempotency_key) VALUES (?,?,?)",
        (event_type, json.dumps(payload, sort_keys=True), key),
    )
    return key


def build_request(row: sqlite3.Row) -> tuple[bytes, dict]:
    body = json.dumps(
        {"event": row["event_type"], "idempotency_key": row["idempotency_key"],
         "data": json.loads(row["payload"])},
        sort_keys=True,
    ).encode()
    headers = {
        "Content-Type": "application/json",
        "X-Event-Type": row["event_type"],
        "Idempotency-Key": row["idempotency_key"],
        **signed_headers(outbound_secret(), body),   # X-Timestamp + X-Signature, stamped at send time
    }
    return body, headers


def _retryable(status: int | None) -> bool:
    return status is None or status >= 500 or status in (408, 429)


def deliver(conn: sqlite3.Connection, row: sqlite3.Row, send: Sender, max_attempts: int = 5,
            base_delay: float = 0.5, sleep: Callable[[float], None] = time.sleep) -> bool:
    """Deliver one outbox event with exponential backoff (base, 2x, 4x, ...).
    Non-retryable 4xx or exhausted retries -> dead_letters."""
    attempts, error = 0, ""
    for attempt in range(1, max_attempts + 1):
        attempts = attempt
        status = None
        body, headers = build_request(row)  # re-stamped on every attempt so retries never go stale
        try:
            status = send(body, headers)
        except Exception as exc:  # network error, timeout...
            error = f"{type(exc).__name__}: {exc}"
        if status is not None and 200 <= status < 300:
            conn.execute("UPDATE webhook_outbox SET status='delivered', attempts=?, last_error=NULL WHERE id=?",
                         (attempts, row["id"]))
            conn.commit()
            log(logger, "webhook_delivered", outbox_id=row["id"], key=row["idempotency_key"],
                attempts=attempts, status=status)
            return True
        if status is not None:
            error = f"HTTP {status}"
        log(logger, "webhook_attempt_failed", level=logging.WARNING, outbox_id=row["id"],
            key=row["idempotency_key"], attempt=attempt, error=error)
        if not _retryable(status):
            break
        if attempt < max_attempts:
            sleep(base_delay * 2 ** (attempt - 1))
    conn.execute("UPDATE webhook_outbox SET status='dead', attempts=?, last_error=? WHERE id=?",
                 (attempts, error, row["id"]))
    conn.execute("INSERT INTO dead_letters(outbox_id, event_type, payload, error, attempts) VALUES (?,?,?,?,?)",
                 (row["id"], row["event_type"], row["payload"], error, attempts))
    conn.commit()
    log(logger, "webhook_dead_lettered", level=logging.ERROR, outbox_id=row["id"],
        key=row["idempotency_key"], attempts=attempts, error=error)
    return False


def dispatch_pending(conn: sqlite3.Connection, send: Sender, **kw) -> dict:
    rows = conn.execute("SELECT * FROM webhook_outbox WHERE status='pending' ORDER BY id").fetchall()
    result = {"delivered": 0, "dead": 0}
    for row in rows:
        result["delivered" if deliver(conn, row, send, **kw) else "dead"] += 1
    return result


def replay_dead_letters(conn: sqlite3.Connection) -> int:
    """Ops tool: after fixing the root cause, push dead events back to pending."""
    cur = conn.execute("UPDATE webhook_outbox SET status='pending', attempts=0 WHERE status='dead'")
    conn.commit()
    return cur.rowcount


def httpx_sender(url: str, timeout: float = 5.0) -> Sender:
    import httpx

    def _send(body: bytes, headers: dict) -> int:
        return httpx.post(url, content=body, headers=headers, timeout=timeout).status_code
    return _send
