"""Live demo of the ERP order-to-cash implementation (Streamlit).

On first load it builds everything from scratch inside a temp directory, using the same code the tests run:
seeded messy legacy export -> AI-assisted field mapping -> migration + reconciliation -> data-quality checks -> reports.
The data is synthetic. No network, no API key, nothing written outside the temp directory (dev mode: ERP_ENV unset).

    streamlit run streamlit_app.py
"""
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

from app import workflow  # noqa: E402
from app.db import connect  # noqa: E402
from app.integrations import (build_request, check_signature, dispatch_pending, outbound_secret,  # noqa: E402
                              replay_dead_letters, sign)
from scripts.demo_data import AS_OF, SETUPS, build_datasets, new_sandbox  # noqa: E402

st.set_page_config(page_title="ERP O2C implementation demo", page_icon="🧾", layout="wide")


def inr(paise_or_rupees: float, paise: bool = False) -> str:
    v = paise_or_rupees / 100 if paise else paise_or_rupees
    return f"₹{v:,.2f}"


@st.cache_resource(show_spinner="Building the demo: generating a messy legacy export, mapping, migrating, reconciling...")
def bootstrap() -> dict:
    """Runs once per server process. Everything lives in a fresh temp directory."""
    return build_datasets(Path(tempfile.mkdtemp(prefix="erp_o2c_demo_")))


data = bootstrap()

# ------------------------------------------------------------------ sidebar
st.sidebar.title("ERP O2C implementation")
st.sidebar.caption("Synthetic data. Everything on this page is computed live from the repo's own code.")
who = st.sidebar.radio("Legacy export to look at", list(SETUPS), key="export_choice", format_func=lambda k: data[k]["label"])
D = data[who]
st.sidebar.markdown(
    f"**{D['summary']['orders_loaded']}** orders loaded of **{D['summary']['orders_read']}** read · "
    f"**{D['summary']['checks_passed']}/{D['summary']['checks_total']}** reconciliation checks · "
    f"**{sum(r['failures'] == 0 for r in D['dq'])}/{len(D['dq'])}** data-quality checks")

st.title("Legacy ERP migration and order-to-cash, end to end")
tabs = st.tabs(["Overview", "Migration and reconciliation", "AI field mapper", "Order workflow (interactive)",
                "Data quality and anomalies"])

# ------------------------------------------------------------------ 1. overview
with tabs[0]:
    rep = D["reports"]
    dso = rep["dso"][0]
    c = st.columns(4)
    c[0].metric("Open AR", inr(dso["open_ar_inr"]))
    c[1].metric("DSO (90-day window)", f"{dso['dso_days']} days")
    c[2].metric("Revenue, last 90 days", inr(dso["revenue_90d_inr"]))
    c[3].metric("Orders loaded", D["summary"]["orders_loaded"])
    st.caption(f"As of {AS_OF}. DSO = open AR ÷ last-90-day invoiced revenue × 90. The synthetic data leaves many old "
               "invoices unpaid, so a high DSO here says nothing about a real business.")
    left, right = st.columns([1, 2])
    with left:
        st.subheader("Orders by status")
        s = pd.DataFrame({"status": list(D["orders_by_status"]), "orders": list(D["orders_by_status"].values())})
        st.dataframe(s, hide_index=True)
        st.subheader("Payment terms in this database")
        st.dataframe(pd.DataFrame(D["terms"]).rename(columns={"payment_terms_days": "terms (days)", "credit_policy": "credit policy"}),
                     hide_index=True)
    with right:
        st.subheader("Revenue invoiced vs cash collected (INR)")
        st.bar_chart(pd.DataFrame(rep["revenue_by_month"]).set_index("month")[["invoiced_inr", "collected_inr"]], stack=False)
    a, b = st.columns(2)
    with a:
        st.subheader("AR ageing: open balance by days past due (INR)")
        ag = pd.DataFrame(rep["ar_ageing"])
        st.bar_chart(ag.assign(bucket=ag["bucket"].str[3:]).set_index("bucket")["balance_inr"])
    with b:
        st.subheader("Top 10 customers by invoiced revenue (INR)")
        tc = pd.DataFrame(rep["top_customers"])
        st.bar_chart(tc.set_index("code")["revenue_inr"])
    with st.expander("Top customers table (open balance, credit used)"):
        st.dataframe(tc, hide_index=True)

# ------------------------------------------------------------------ 2. migration + reconciliation
with tabs[1]:
    S = D["summary"]
    st.markdown("The migrated total is **re-read from the database**, not taken from the ETL's own counters. "
                "Every row is either loaded, a removed duplicate, or rejected with a reason.")
    c = st.columns(4)
    c[0].metric("Orders read", S["orders_read"])
    c[1].metric("Loaded", S["orders_loaded"])
    c[2].metric("Exact duplicates removed", S["orders_exact_duplicates"])
    c[3].metric("Rejected", S["orders_rejected"])
    c = st.columns(4)
    c[0].metric("Legacy header total", inr(S["legacy_total_paise"], paise=True))
    c[1].metric("Migrated total", inr(S["migrated_total_paise"], paise=True))
    c[2].metric("Rejected total", inr(S["rejected_total_paise"], paise=True))
    c[3].metric("Unexplained difference",
                inr(S["legacy_total_paise"] - S["migrated_total_paise"] - S["rejected_total_paise"], paise=True))
    st.subheader(f"Reconciliation checks: {S['checks_passed']}/{S['checks_total']} passed")
    st.dataframe(pd.DataFrame([{"check": n, "result": "PASS" if ok else "FAIL", "numbers": nums}
                               for n, ok, nums in S["checks"]]), hide_index=True)
    left, right = st.columns([1, 2])
    with left:
        st.subheader("Rejected orders by reason")
        st.dataframe(pd.DataFrame(S["reject_reasons"].most_common(), columns=["reason", "orders"]), hide_index=True)
    with right:
        st.subheader("Rejected order rows (for the customer to fix at source)")
        ro = pd.DataFrame(S["rejected_orders"])
        ro["header_total"] = ro["header_total_paise"].map(lambda p: inr(p, paise=True) if pd.notna(p) else "n/a")
        st.dataframe(ro[["order_no", "reason", "header_total"]], hide_index=True)
    with st.expander(f"Rejected line rows ({len(S['rejected_lines'])}) and customers ({len(S['rejected_customers'])})"):
        st.dataframe(pd.DataFrame(S["rejected_lines"]), hide_index=True)
        st.dataframe(pd.DataFrame(S["rejected_customers"]), hide_index=True)
    with st.expander("Full reconciliation report (markdown, as written by the pipeline)"):
        st.markdown(D["report_md"])

# ------------------------------------------------------------------ 3. AI field mapper
with tabs[2]:
    spec = D["spec"]
    st.markdown(
        "An **offline, deterministic** model (name TF-IDF / difflib similarity plus value profiling) proposes which legacy column "
        f"feeds which target field. Confidence = 0.55 × name + 0.45 × value profile. Below **{spec['threshold']}** the column is "
        "flagged and the migration **blocks** until a human confirms it. No LLM is used here.")
    c = st.columns(4)
    flagged = spec["needs_review"] + spec["reviewed"]
    total_cols = sum(len(f["columns"]) for f in spec["files"].values())
    c[0].metric("Columns", total_cols)
    c[1].metric("Auto-mapped", total_cols - flagged)
    c[2].metric("Flagged for human review", flagged)
    c[3].metric("Still unconfirmed", spec["needs_review"])
    rows = []
    for fname, res in spec["files"].items():
        for col, m in res["columns"].items():
            rows.append({"file": fname, "legacy column": col, "target field": f"{res['entity']}.{m['target']}",
                         "model proposed": m.get("proposed_target") or m["target"], "confidence": m["confidence"],
                         "name score": m.get("name_score"), "value profile": m.get("profile_score"),
                         "detected type": m["profile"],
                         "status": {"auto": "auto", "reviewed": "FLAGGED, confirmed by human",
                                    "needs_review": "FLAGGED, needs review"}[m["status"]],
                         "examples": ", ".join(m["examples"])})
    df = pd.DataFrame(rows)
    only_flagged = st.checkbox("Show only flagged columns", value=False)
    st.dataframe(df[df["status"] != "auto"] if only_flagged else df, hide_index=True)
    st.subheader("What happens without the human confirmation?")
    blocked = D["blocked_without_review"]
    st.write(f"With no reviewer overrides the model leaves **{len(blocked)}** problems, so `migrate_legacy.py` refuses to load:")
    st.code("\n".join(blocked) or "nothing blocked", language="text")
    if who == "B":
        st.info("Customer B uses a different ERP's column names. It was onboarded with **0 code changes**: "
                f"{spec['reviewed']} human confirmations in `customers/customer_b/overrides.json`, then an identical reconciliation.")
    st.caption("Honest limits: it is a heuristic, not a trained model, and it only sees column names and value shapes.")

# ------------------------------------------------------------------ 4. interactive workflow
with tabs[3]:
    if "sandbox" not in st.session_state:
        st.session_state["sandbox"] = str(Path(tempfile.gettempdir()) / f"erp_sandbox_{uuid.uuid4().hex[:10]}.db")
        new_sandbox(st.session_state["sandbox"])
    conn = connect(st.session_state["sandbox"])
    st.markdown("A private sandbox database (yours only). Three buyers have different rules: **DEMO** blocks orders over its "
                "₹10,000 limit, **SLOW** gets 60-day terms, **MONI** is monitor-only (allowed over limit, but audited).")
    with st.expander("Try this", expanded=False):
        st.markdown("1. Create **5 × RICE** for DEMO (₹6,000) and approve it: it is invoiced automatically.\n"
                    "2. Create another **5 × RICE** and approve it: **credit limit exceeded** (₹12,000 > ₹10,000).\n"
                    "3. Record a **partial** payment on the first invoice: status becomes `partially_paid`, exposure drops.\n"
                    "4. Approve the second order again, then pay everything: `paid`.\n"
                    "5. Watch the outbox: deliver with a healthy receiver, or with a failing one to create a dead letter and replay it.")
    cust_rows = conn.execute("SELECT code, name FROM customers ORDER BY code").fetchall()
    prod_rows = conn.execute("SELECT sku, name, unit_price_paise FROM products ORDER BY sku").fetchall()

    c1, c2 = st.columns(2)
    with c1:
        st.subheader("1. Create a draft order (sales)")
        with st.form("create"):
            cust = st.selectbox("Customer", [r["code"] for r in cust_rows], key="new_customer",
                                format_func=lambda c: next(r["name"] for r in cust_rows if r["code"] == c))
            sku = st.selectbox("Product", [r["sku"] for r in prod_rows], key="new_sku",
                               format_func=lambda s: next(f"{r['sku']}: {r['name']} @ {inr(r['unit_price_paise'], True)}"
                                                          for r in prod_rows if r["sku"] == s))
            qty = st.number_input("Quantity", min_value=1, max_value=100, value=5, key="new_qty")
            if st.form_submit_button("Create order"):
                try:
                    oid = workflow.create_order(conn, cust, [(sku, int(qty))], "demo:sales")
                    conn.commit()
                    o = workflow.get_order(conn, oid)
                    st.success(f"Created {o['order_no']} for {inr(o['total_paise'], True)} (draft)")
                except ValueError as exc:
                    conn.rollback()
                    st.error(str(exc))
    with c2:
        st.subheader("2. Approve (finance): credit check + auto-invoice")
        drafts = conn.execute("SELECT o.id, o.order_no, c.code, o.total_paise FROM sales_orders o JOIN customers c ON c.id=o.customer_id"
                              " WHERE o.status='draft' ORDER BY o.id").fetchall()
        if drafts:
            pick = st.selectbox("Draft order", [d["id"] for d in drafts],
                                format_func=lambda i: next(f"{d['order_no']} · {d['code']} · {inr(d['total_paise'], True)}"
                                                           for d in drafts if d["id"] == i))
            if st.button("Approve order", key="approve_btn"):
                try:
                    inv = workflow.approve(conn, pick, "demo:finance")
                    conn.commit()
                    st.success(f"Approved and invoiced: {inv['invoice_no']}, due {inv['due_date']}, {inr(inv['amount'])}")
                except workflow.CreditLimitError as exc:
                    conn.rollback()
                    st.error(f"Blocked by the credit check: {exc}")
                except workflow.WorkflowError as exc:
                    conn.rollback()
                    st.error(str(exc))
        else:
            st.info("No draft orders yet. Create one on the left.")

    st.subheader("3. Record a payment (finance or the signed payment webhook)")
    open_inv = conn.execute(
        """SELECT i.invoice_no, i.amount_paise, i.due_date, c.code,
                  i.amount_paise - COALESCE((SELECT SUM(amount_paise) FROM payments WHERE invoice_id=i.id), 0) AS balance
           FROM invoices i JOIN sales_orders o ON o.id=i.order_id JOIN customers c ON c.id=o.customer_id
           WHERE o.status IN ('invoiced','partially_paid') ORDER BY i.id""").fetchall()
    if open_inv:
        p1, p2, p3 = st.columns([2, 1, 1])
        inv_no = p1.selectbox("Open invoice", [r["invoice_no"] for r in open_inv],
                              format_func=lambda n: next(f"{r['invoice_no']} · {r['code']} · balance {inr(r['balance'], True)}"
                                                         for r in open_inv if r["invoice_no"] == n))
        row = next(r for r in open_inv if r["invoice_no"] == inv_no)
        mode = p2.radio("Amount", ["Partial (40%)", "Full balance", "Overpay (should fail)"], key="pay_mode")
        amount = {"Partial (40%)": round(row["balance"] * 0.4), "Full balance": row["balance"],
                  "Overpay (should fail)": row["balance"] + 100}[mode]
        p3.write(f"Amount: **{inr(amount, True)}**")
        if p3.button("Record payment", key="pay_btn"):
            try:
                res = workflow.apply_payment(conn, inv_no, int(amount), f"ui-{uuid.uuid4().hex[:8]}",
                                             AS_OF, "demo:payment")
                conn.commit()
                st.success(f"Payment recorded: invoice is now **{res['invoice_status']}**")
            except (ValueError, workflow.WorkflowError) as exc:
                conn.rollback()
                st.error(f"Rejected: {exc}")
    else:
        st.info("No open invoices yet. Approve an order first.")

    st.subheader("Orders")
    orders = conn.execute(
        """SELECT o.order_no AS order_no, c.code AS customer, o.status AS status, o.total_paise/100.0 AS total_inr,
                  i.invoice_no AS invoice, i.due_date AS due_date,
                  COALESCE((SELECT SUM(amount_paise) FROM payments WHERE invoice_id=i.id),0)/100.0 AS paid_inr
           FROM sales_orders o JOIN customers c ON c.id=o.customer_id LEFT JOIN invoices i ON i.order_id=o.id
           ORDER BY o.id DESC""").fetchall()
    st.dataframe(pd.DataFrame([dict(r) for r in orders]), hide_index=True)

    st.subheader("4. Webhook outbox and dead letters")
    st.caption("Events are queued in the same transaction as the business change. A worker delivers them with retries; "
               "exhausted events go to dead letters and can be replayed.")
    b1, b2, b3 = st.columns(3)
    if b1.button("Deliver pending (receiver healthy)", key="deliver_ok"):
        st.info(f"Result: {dispatch_pending(conn, lambda body, headers: 200, sleep=lambda s: None)}")
    if b2.button("Deliver pending (receiver down: 503)", key="deliver_down"):
        st.warning(f"Result after 3 attempts each: {dispatch_pending(conn, lambda body, headers: 503, max_attempts=3, sleep=lambda s: None)}")
    if b3.button("Replay dead letters", key="replay_btn"):
        st.info(f"{replay_dead_letters(conn)} dead event(s) moved back to pending")
    o1, o2 = st.columns(2)
    outbox = [dict(r) for r in conn.execute("SELECT id, event_type, idempotency_key, status, attempts, last_error FROM webhook_outbox ORDER BY id DESC")]
    dead = [dict(r) for r in conn.execute("SELECT outbox_id, event_type, error, attempts FROM dead_letters ORDER BY id DESC")]
    o1.markdown(f"**Outbox** ({len(outbox)})")
    o1.dataframe(pd.DataFrame(outbox), hide_index=True)
    o2.markdown(f"**Dead letters** ({len(dead)})")
    o2.dataframe(pd.DataFrame(dead), hide_index=True)

    with st.expander("Signed webhooks: try a valid, stale or tampered request"):
        row = conn.execute("SELECT * FROM webhook_outbox ORDER BY id DESC LIMIT 1").fetchone()
        if row is None:
            st.info("Approve an order to create an outbound event to inspect.")
        else:
            body, headers = build_request(row)
            st.code("\n".join(f"{k}: {v}" for k, v in headers.items()), language="text")
            case = st.radio("Receiver gets", ["Valid", "Stale (signed 10 minutes ago)", "Tampered body"], horizontal=True)
            import time
            if case == "Valid":
                ts, sig, payload = headers["X-Timestamp"], headers["X-Signature"], body
            elif case.startswith("Stale"):
                ts = str(int(time.time()) - 600)
                sig, payload = sign(outbound_secret(), body, ts), body
            else:
                ts, sig, payload = headers["X-Timestamp"], headers["X-Signature"], body.replace(b"invoice", b"INVOICE")
            problem = check_signature(outbound_secret(), payload, sig, ts)
            if problem is None:
                st.success("Accepted: signature valid and timestamp within ±300 s")
            else:
                st.error(f"Rejected: {problem}")

    with st.expander("Audit log (last 20 entries)"):
        st.dataframe(pd.DataFrame([dict(r) for r in conn.execute(
            "SELECT id, entity, entity_id, action, actor FROM audit_log ORDER BY id DESC LIMIT 20")]), hide_index=True)
    if st.button("Reset my sandbox"):
        conn.close()
        Path(st.session_state["sandbox"]).unlink(missing_ok=True)
        del st.session_state["sandbox"]
        st.rerun()
    conn.close()

# ------------------------------------------------------------------ 5. data quality + anomalies
with tabs[4]:
    dq = D["dq"]
    ok = sum(r["failures"] == 0 for r in dq)
    st.subheader(f"{ok}/{len(dq)} data-quality checks passed")
    st.dataframe(pd.DataFrame([{"check": r["check"], "result": "PASS" if r["failures"] == 0 else "FAIL",
                                "failing rows": r["failures"]} for r in dq]), hide_index=True)
    st.subheader(f"{len(D['anomalies'])} statistical anomaly flag(s) on order totals")
    st.caption("Log-transformed z-score (|z| > 3) or Tukey IQR fences. Warnings for a human to look at, not failures. "
               "On this synthetic data they are just the tails of the distribution.")
    st.dataframe(pd.DataFrame(D["anomalies"]), hide_index=True)
