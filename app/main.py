"""FastAPI service: master data, sales orders, workflow, webhooks, reports.
Auth: every business endpoint needs an X-API-Key header that maps to a user with a role."""
import json
from datetime import date
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

from . import workflow
from .db import ROOT, connect, init_db, to_paise
from .integrations import inbound_secret, outbound_secret, verify
from .config import assert_production_config
from .logging_util import get_logger, log

logger = get_logger("erp.api")
assert_production_config()  # refuses to start in ERP_ENV=production with demo keys or default secrets
app = FastAPI(title="ERP O2C Implementation", version="1.0.0")
app.state.mock_received = {}      # mock accounting system: idempotency_key -> body
app.state.mock_fail_next = 0      # make the mock return 503 N times (to demo retries)

REPORTS_DIR = ROOT / "reports"


def get_conn():
    conn = connect()
    init_db(conn)
    try:
        yield conn
    finally:
        conn.close()


def require(*roles):
    def dep(x_api_key: str | None = Header(default=None), conn=Depends(get_conn)) -> dict:
        if not x_api_key:
            raise HTTPException(401, "missing X-API-Key")
        user = conn.execute("SELECT * FROM users WHERE api_key=?", (x_api_key,)).fetchone()
        if user is None:
            raise HTTPException(401, "invalid API key")
        if user["role"] not in roles:
            log(logger, "permission_denied", user=user["username"], role=user["role"], needed=list(roles))
            raise HTTPException(403, f"role '{user['role']}' not allowed")
        return dict(user)
    return dep


ANY = ("admin", "sales", "finance")


class CustomerIn(BaseModel):
    code: str = Field(min_length=1)
    name: str = Field(min_length=1)
    credit_limit: float = Field(ge=0)


class ProductIn(BaseModel):
    sku: str = Field(min_length=1)
    name: str = Field(min_length=1)
    unit_price: float = Field(ge=0)


class LineIn(BaseModel):
    sku: str
    qty: int = Field(gt=0)


class OrderIn(BaseModel):
    customer_code: str
    lines: list[LineIn] = Field(min_length=1)


class PaymentIn(BaseModel):
    invoice_no: str
    amount: float = Field(gt=0)
    external_ref: str = Field(min_length=1)
    paid_at: str


@app.get("/health")
def health(conn=Depends(get_conn)):
    conn.execute("SELECT 1")
    pending = conn.execute("SELECT COUNT(*) FROM webhook_outbox WHERE status='pending'").fetchone()[0]
    dead = conn.execute("SELECT COUNT(*) FROM dead_letters").fetchone()[0]
    return {"status": "ok" if dead == 0 else "degraded", "database": "ok", "version": app.version,
            "webhook_outbox_pending": pending, "dead_letters": dead}


@app.get("/metrics")
def metrics(user=Depends(require("admin", "finance")), conn=Depends(get_conn)):
    """Operational counters as JSON: webhook outcomes, dead letters, order pipeline, last migration run."""
    q = lambda sql: conn.execute(sql).fetchall()  # noqa: E731
    outbox = {r[0]: r[1] for r in q("SELECT status, COUNT(*) FROM webhook_outbox GROUP BY status")}
    orders = {r[0]: r[1] for r in q("SELECT status, COUNT(*) FROM sales_orders GROUP BY status")}
    attempts = q("SELECT COALESCE(SUM(attempts),0), COALESCE(SUM(CASE WHEN attempts>1 THEN attempts-1 ELSE 0 END),0)"
                 " FROM webhook_outbox")[0]
    last = conn.execute("SELECT * FROM migration_runs ORDER BY id DESC LIMIT 1").fetchone()
    return {
        "webhooks": {"delivered": outbox.get("delivered", 0), "pending": outbox.get("pending", 0),
                     "dead": outbox.get("dead", 0), "dead_letters_total": q("SELECT COUNT(*) FROM dead_letters")[0][0],
                     "delivery_attempts": attempts[0], "retries": attempts[1]},
        "orders_by_status": orders,
        "payments": q("SELECT COUNT(*) FROM payments")[0][0],
        "open_ar_inr": round(sum(workflow.open_ar_paise(conn, r[0]) for r in q("SELECT id FROM customers")) / 100, 2),
        "last_migration": dict(last) if last else None,
    }


@app.post("/customers", status_code=201)
def create_customer(body: CustomerIn, user=Depends(require("admin")), conn=Depends(get_conn)):
    try:
        cur = conn.execute("INSERT INTO customers(code, name, credit_limit_paise) VALUES (?,?,?)",
                           (body.code.strip().upper(), body.name.strip(), to_paise(body.credit_limit)))
    except Exception as exc:
        raise HTTPException(409, f"customer exists: {exc}")
    workflow.audit(conn, "customer", cur.lastrowid, "create", user["username"])
    conn.commit()
    return {"id": cur.lastrowid, "code": body.code.strip().upper()}


@app.get("/customers")
def list_customers(user=Depends(require(*ANY)), conn=Depends(get_conn)):
    rows = conn.execute("SELECT code, name, credit_limit_paise FROM customers ORDER BY code").fetchall()
    return [{"code": r["code"], "name": r["name"], "credit_limit": r["credit_limit_paise"] / 100} for r in rows]


@app.post("/products", status_code=201)
def create_product(body: ProductIn, user=Depends(require("admin")), conn=Depends(get_conn)):
    try:
        cur = conn.execute("INSERT INTO products(sku, name, unit_price_paise) VALUES (?,?,?)",
                           (body.sku.strip().upper(), body.name.strip(), to_paise(body.unit_price)))
    except Exception as exc:
        raise HTTPException(409, f"product exists: {exc}")
    conn.commit()
    return {"id": cur.lastrowid, "sku": body.sku.strip().upper()}


def order_view(conn, order_id: int) -> dict:
    o = workflow.get_order(conn, order_id)
    lines = conn.execute(
        """SELECT p.sku, l.qty, l.unit_price_paise, l.line_total_paise FROM order_lines l
           JOIN products p ON p.id = l.product_id WHERE l.order_id=? ORDER BY l.id""", (order_id,)).fetchall()
    inv = conn.execute("SELECT invoice_no, due_date FROM invoices WHERE order_id=?", (order_id,)).fetchone()
    return {"id": o["id"], "order_no": o["order_no"], "status": o["status"], "total": o["total_paise"] / 100,
            "lines": [{"sku": r["sku"], "qty": r["qty"], "unit_price": r["unit_price_paise"] / 100,
                       "line_total": r["line_total_paise"] / 100} for r in lines],
            "invoice": dict(inv) if inv else None}


@app.post("/orders", status_code=201)
def create_order(body: OrderIn, user=Depends(require("sales", "admin")), conn=Depends(get_conn)):
    workflow.begin_write(conn)  # order numbers are allocated under the write lock, so they cannot collide
    cust = conn.execute("SELECT id FROM customers WHERE code=?", (body.customer_code.strip().upper(),)).fetchone()
    if cust is None:
        conn.rollback()
        raise HTTPException(422, "unknown customer_code")
    priced = []
    for line in body.lines:
        p = conn.execute("SELECT id, unit_price_paise FROM products WHERE sku=?",
                         (line.sku.strip().upper(),)).fetchone()
        if p is None:
            conn.rollback()
            raise HTTPException(422, f"unknown sku {line.sku}")
        priced.append((p["id"], line.qty, p["unit_price_paise"], line.qty * p["unit_price_paise"]))
    next_no = conn.execute("SELECT COALESCE(MAX(CAST(SUBSTR(order_no, 4) AS INTEGER)), 0) + 1 "
                           "FROM sales_orders WHERE order_no LIKE 'SO-%'").fetchone()[0]
    cur = conn.execute(
        "INSERT INTO sales_orders(order_no, customer_id, order_date, total_paise, created_by) VALUES (?,?,?,?,?)",
        (f"SO-{next_no:06d}", cust["id"], date.today().isoformat(), sum(x[3] for x in priced), user["username"]))
    oid = cur.lastrowid
    conn.executemany("INSERT INTO order_lines(order_id, product_id, qty, unit_price_paise, line_total_paise)"
                     " VALUES (?,?,?,?,?)", [(oid, *x) for x in priced])
    workflow.audit(conn, "sales_order", oid, "create", user["username"])
    conn.commit()
    log(logger, "order_created", order_id=oid, user=user["username"])
    return order_view(conn, oid)


@app.get("/orders/{order_id}")
def get_order(order_id: int, user=Depends(require(*ANY)), conn=Depends(get_conn)):
    try:
        return order_view(conn, order_id)
    except KeyError:
        raise HTTPException(404, "order not found")


def _run_transition(conn, fn):
    try:
        result = fn()
        conn.commit()
        return result
    except KeyError:
        conn.rollback()
        raise HTTPException(404, "order not found")
    except workflow.CreditLimitError as exc:
        conn.rollback()
        raise HTTPException(422, str(exc))
    except workflow.WorkflowError as exc:
        conn.rollback()
        raise HTTPException(409, str(exc))


@app.post("/orders/{order_id}/approve")
def approve_order(order_id: int, user=Depends(require("finance", "admin")), conn=Depends(get_conn)):
    invoice = _run_transition(conn, lambda: workflow.approve(conn, order_id, user["username"]))
    return {"order": order_view(conn, order_id), "invoice": invoice}


@app.post("/orders/{order_id}/cancel")
def cancel_order(order_id: int, user=Depends(require("sales", "admin")), conn=Depends(get_conn)):
    _run_transition(conn, lambda: workflow.transition(conn, order_id, "cancelled", user["username"]))
    return order_view(conn, order_id)


@app.post("/webhooks/payments")
async def payment_webhook(request: Request, x_signature: str | None = Header(default=None),
                          conn=Depends(get_conn)):
    """Inbound payment notification from the payment gateway; authenticated by HMAC signature."""
    raw = await request.body()
    if not verify(inbound_secret(), raw, x_signature):
        log(logger, "inbound_signature_invalid", path="/webhooks/payments")
        raise HTTPException(401, "invalid signature")
    try:
        body = PaymentIn(**json.loads(raw))
    except Exception as exc:
        raise HTTPException(422, f"bad payload: {exc}")
    try:
        result = workflow.apply_payment(conn, body.invoice_no, to_paise(body.amount), body.external_ref,
                                        body.paid_at, "webhook:payment-gateway")
        conn.commit()
    except KeyError:
        conn.rollback()
        raise HTTPException(404, "unknown invoice")
    except (ValueError, workflow.WorkflowError) as exc:
        conn.rollback()
        raise HTTPException(422, str(exc))
    return result


@app.post("/mock/accounting/events")
async def mock_accounting(request: Request, x_signature: str | None = Header(default=None),
                          idempotency_key: str | None = Header(default=None)):
    """Stand-in for the customer's accounting system: verifies signature, dedupes by Idempotency-Key."""
    raw = await request.body()
    if app.state.mock_fail_next > 0:
        app.state.mock_fail_next -= 1
        raise HTTPException(503, "temporarily unavailable")
    if not verify(outbound_secret(), raw, x_signature):
        raise HTTPException(401, "invalid signature")
    if idempotency_key in app.state.mock_received:
        return {"status": "duplicate_ignored"}
    app.state.mock_received[idempotency_key] = json.loads(raw)
    return {"status": "accepted"}


@app.get("/reports/{name}")
def run_report(name: str, as_of: str | None = None, user=Depends(require("finance", "admin")),
               conn=Depends(get_conn)):
    path = REPORTS_DIR / f"{name}.sql"
    if not name.replace("_", "").isalnum() or not path.exists():
        raise HTTPException(404, "unknown report")
    rows = conn.execute(path.read_text(), {"as_of": as_of or date.today().isoformat()}).fetchall()
    return [dict(r) for r in rows]
