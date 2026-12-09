"""Order-to-cash workflow: state machine, credit check, auto-invoice, payment application."""
import sqlite3
from datetime import date, timedelta

from .integrations import enqueue_event
from .logging_util import get_logger, log

logger = get_logger("erp.workflow")

TRANSITIONS = {
    "draft": {"approved", "cancelled"},
    "approved": {"invoiced", "cancelled"},
    "invoiced": {"paid"},
    "paid": set(),
    "cancelled": set(),
}
PAYMENT_TERMS_DAYS = 30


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
           WHERE o.customer_id = ? AND o.status = 'invoiced'""",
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
            exposure_paise=exposure, limit_paise=cust["credit_limit_paise"])
        raise CreditLimitError(
            f"credit limit exceeded for {cust['code']}: exposure {exposure / 100:.2f} > limit "
            f"{cust['credit_limit_paise'] / 100:.2f}")
    transition(conn, order_id, "approved", actor)
    return auto_invoice(conn, order_id, actor, today)


def auto_invoice(conn, order_id: int, actor: str, invoice_date: date) -> dict:
    order = get_order(conn, order_id)
    inv_no = f"INV-{order['order_no']}"
    due = invoice_date + timedelta(days=PAYMENT_TERMS_DAYS)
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
    status = "partially_paid"
    if paid_so_far + amount_paise == inv["amount_paise"]:
        transition(conn, inv["order_id"], "paid", actor)
        status = "paid"
        enqueue_event(conn, "invoice.paid", inv["id"], {"invoice_no": invoice_no, "paid_at": paid_at})
    log(logger, "payment_applied", invoice_no=invoice_no, amount_paise=amount_paise,
        external_ref=external_ref, result=status)
    return {"duplicate": False, "payment_id": cur.lastrowid, "invoice_status": status}
