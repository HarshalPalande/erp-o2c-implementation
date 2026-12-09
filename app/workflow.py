"""Order-to-cash workflow: state machine, credit check, auto-invoice, payment application."""
import sqlite3
from datetime import date, timedelta

from .integrations import enqueue_event
from .logging_util import get_logger, log

logger = get_logger("erp.workflow")

TRANSITIONS = {
    "draft": {"approved", "cancelled"},
    "approved": {"invoiced", "cancelled"},
    "invoiced": {"partially_paid", "paid"},
    "partially_paid": {"paid"},   # further partial payments keep the status; the final one moves it to paid
    "paid": set(),
    "cancelled": set(),
}
DEFAULT_PAYMENT_TERMS_DAYS = 30   # used only when a customer has no value of their own
OPEN_STATUSES = ("invoiced", "partially_paid")  # orders that still carry receivables


class WorkflowError(Exception):
    """Illegal state transition."""


class CreditLimitError(WorkflowError):
    """Approval would push the customer above their credit limit."""


def begin_write(conn) -> None:
    """Take SQLite's write lock *before* reading anything the decision depends on.
    Without this, two requests can both pass the credit check (or both apply a payment) against the same
    stale numbers. BEGIN IMMEDIATE makes the second request wait, then re-read fresh data.
    On PostgreSQL the equivalent is SELECT ... FOR UPDATE on the customer / invoice row."""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")


def audit(conn, entity, entity_id, action, actor):
    conn.execute("INSERT INTO audit_log(entity, entity_id, action, actor) VALUES (?,?,?,?)",
                 (entity, entity_id, action, actor))


def get_order(conn, order_id):
    row = conn.execute("SELECT * FROM sales_orders WHERE id=?", (order_id,)).fetchone()
    if row is None:
        raise KeyError(order_id)
    return row


def transition(conn, order_id: int, new_status: str, actor: str) -> None:
    begin_write(conn)
    order = get_order(conn, order_id)
    if new_status not in TRANSITIONS[order["status"]]:
        raise WorkflowError(f"cannot move order {order['order_no']} from {order['status']} to {new_status}")
    conn.execute("UPDATE sales_orders SET status=? WHERE id=?", (new_status, order_id))
    audit(conn, "sales_order", order_id, f"{order['status']}->{new_status}", actor)
    log(logger, "order_transition", order_no=order["order_no"], from_status=order["status"],
        to_status=new_status, actor=actor)


def open_ar_paise(conn, customer_id: int) -> int:
    """Outstanding receivables = invoiced amount minus payments, for unpaid invoices."""
    return conn.execute(
        """SELECT COALESCE(SUM(i.amount_paise - COALESCE(p.paid, 0)), 0)
           FROM invoices i JOIN sales_orders o ON o.id = i.order_id
           LEFT JOIN (SELECT invoice_id, SUM(amount_paise) paid FROM payments GROUP BY invoice_id) p
                  ON p.invoice_id = i.id
           WHERE o.customer_id = ? AND o.status IN ('invoiced', 'partially_paid')""",
        (customer_id,),
    ).fetchone()[0]


def approve(conn, order_id: int, actor: str, today: date | None = None) -> dict:
    """Approve a draft order. Automation: credit check, then auto-invoice + outbound event."""
    today = today or date.today()
    begin_write(conn)  # lock first: the credit check below must see every concurrent approval
    order = get_order(conn, order_id)
    if order["status"] != "draft":
        raise WorkflowError(f"only draft orders can be approved (order is {order['status']})")
    if order["total_paise"] <= 0:
        raise WorkflowError("order has no lines")
    cust = conn.execute("SELECT * FROM customers WHERE id=?", (order["customer_id"],)).fetchone()
    exposure = open_ar_paise(conn, cust["id"]) + order["total_paise"]
    if exposure > cust["credit_limit_paise"]:
        log(logger, "credit_check_failed", order_no=order["order_no"], customer=cust["code"],
            exposure_paise=exposure, limit_paise=cust["credit_limit_paise"], policy=cust["credit_policy"])
        if cust["credit_policy"] == "monitor":
            # per-customer policy: allow, but leave a trail for finance to review
            audit(conn, "sales_order", order_id, "credit_limit_exceeded_allowed_by_policy", actor)
        else:
            raise CreditLimitError(
                f"credit limit exceeded for {cust['code']}: exposure {exposure / 100:.2f} > limit "
                f"{cust['credit_limit_paise'] / 100:.2f}")
    transition(conn, order_id, "approved", actor)
    return auto_invoice(conn, order_id, actor, today)


def auto_invoice(conn, order_id: int, actor: str, invoice_date: date) -> dict:
    order = get_order(conn, order_id)
    inv_no = f"INV-{order['order_no']}"
    terms = conn.execute("SELECT payment_terms_days FROM customers WHERE id=?", (order["customer_id"],)).fetchone()
    due = invoice_date + timedelta(days=terms[0] if terms else DEFAULT_PAYMENT_TERMS_DAYS)
    cur = conn.execute(
        "INSERT INTO invoices(invoice_no, order_id, invoice_date, due_date, amount_paise) VALUES (?,?,?,?,?)",
        (inv_no, order_id, invoice_date.isoformat(), due.isoformat(), order["total_paise"]))
    transition(conn, order_id, "invoiced", "system:auto-invoice")
    invoice = {"invoice_no": inv_no, "order_no": order["order_no"], "invoice_date": invoice_date.isoformat(),
               "due_date": due.isoformat(), "amount": order["total_paise"] / 100}
    enqueue_event(conn, "invoice.created", cur.lastrowid, invoice)
    return invoice


def apply_payment(conn, invoice_no: str, amount_paise: int, external_ref: str, paid_at: str,
                  actor: str) -> dict:
    """Idempotent on external_ref: the same payment notification twice is recorded once."""
    begin_write(conn)  # serialises concurrent payments so the balance check cannot be raced
    existing = conn.execute("SELECT * FROM payments WHERE external_ref=?", (external_ref,)).fetchone()
    if existing:
        return {"duplicate": True, "payment_id": existing["id"]}
    inv = conn.execute("SELECT * FROM invoices WHERE invoice_no=?", (invoice_no,)).fetchone()
    if inv is None:
        raise KeyError(invoice_no)
    if amount_paise <= 0:
        raise ValueError("amount must be positive")
    paid_so_far = conn.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE invoice_id=?",
                               (inv["id"],)).fetchone()[0]
    if paid_so_far + amount_paise > inv["amount_paise"]:
        raise ValueError("payment exceeds invoice balance")
    cur = conn.execute("INSERT INTO payments(invoice_id, amount_paise, paid_at, external_ref) VALUES (?,?,?,?)",
                       (inv["id"], amount_paise, paid_at, external_ref))
    if paid_so_far + amount_paise == inv["amount_paise"]:
        transition(conn, inv["order_id"], "paid", actor)
        status = "paid"
        enqueue_event(conn, "invoice.paid", inv["id"], {"invoice_no": invoice_no, "paid_at": paid_at})
    else:
        status = "partially_paid"
        if get_order(conn, inv["order_id"])["status"] == "invoiced":  # first partial payment moves the order
            transition(conn, inv["order_id"], "partially_paid", actor)
    log(logger, "payment_applied", invoice_no=invoice_no, amount_paise=amount_paise,
        external_ref=external_ref, result=status)
    return {"duplicate": False, "payment_id": cur.lastrowid, "invoice_status": status}


def create_order(conn, customer_code: str, lines: list[tuple[str, int]], actor: str, today: date | None = None) -> int:
    """Create a draft order from (sku, qty) pairs priced from master data. Order numbers are allocated under the
    write lock so concurrent callers cannot collide. Raises ValueError for an unknown customer / SKU / quantity.
    The caller commits (or rolls back)."""
    begin_write(conn)
    cust = conn.execute("SELECT id FROM customers WHERE code=?", (customer_code.strip().upper(),)).fetchone()
    if cust is None:
        raise ValueError("unknown customer_code")
    priced = []
    for sku, qty in lines:
        if qty <= 0:
            raise ValueError("quantity must be positive")
        p = conn.execute("SELECT id, unit_price_paise FROM products WHERE sku=?", (sku.strip().upper(),)).fetchone()
        if p is None:
            raise ValueError(f"unknown sku {sku}")
        priced.append((p["id"], qty, p["unit_price_paise"], qty * p["unit_price_paise"]))
    if not priced:
        raise ValueError("order has no lines")
    next_no = conn.execute("SELECT COALESCE(MAX(CAST(SUBSTR(order_no, 4) AS INTEGER)), 0) + 1 "
                           "FROM sales_orders WHERE order_no LIKE 'SO-%'").fetchone()[0]
    cur = conn.execute(
        "INSERT INTO sales_orders(order_no, customer_id, order_date, total_paise, created_by) VALUES (?,?,?,?,?)",
        (f"SO-{next_no:06d}", cust["id"], (today or date.today()).isoformat(), sum(x[3] for x in priced), actor))
    oid = cur.lastrowid
    conn.executemany("INSERT INTO order_lines(order_id, product_id, qty, unit_price_paise, line_total_paise)"
                     " VALUES (?,?,?,?,?)", [(oid, *x) for x in priced])
    audit(conn, "sales_order", oid, "create", actor)
    return oid
