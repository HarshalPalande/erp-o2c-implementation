"""Headless run of streamlit_app.py with Streamlit's AppTest: the demo builds itself, renders without exceptions,
and the interactive workflow tab behaves like the API (credit block, partial payment, dead letters)."""
import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from conftest import ROOT  # noqa: E402


def _app():
    at = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=60)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def _text(at):
    return " ".join([m.value for m in at.markdown] + [s.value for s in at.success] + [e.value for e in at.error]
                    + [i.value for i in at.info] + [w.value for w in at.warning])


def _create(at, customer="DEMO", sku="RICE", qty=5):
    at.selectbox(key="new_customer").set_value(customer)
    at.selectbox(key="new_sku").set_value(sku)
    at.number_input(key="new_qty").set_value(qty)
    next(b for b in at.button if b.label == "Create order").click()
    at.run()
    assert not at.exception, [e.value for e in at.exception]


def test_app_builds_and_renders_every_tab_for_both_customers():
    at = _app()
    assert len(at.tabs) == 5
    assert [m.label for m in at.metric][:2] == ["Open AR", "DSO (90-day window)"]
    assert at.metric[0].value.startswith("₹5,657,886")
    at.radio(key="export_choice").set_value("B").run()
    assert not at.exception, [e.value for e in at.exception]
    assert "Customer B" in at.sidebar.radio[0].options[1]


def test_credit_block_partial_payment_and_dead_letters():
    at = _app()
    _create(at)
    at.button(key="approve_btn").click().run()
    assert any("Approved and invoiced" in s.value for s in at.success)
    _create(at)                                           # second 5 x 6,000 on a 10,000 limit
    at.button(key="approve_btn").click().run()
    assert any("credit limit exceeded" in e.value for e in at.error)
    at.radio(key="pay_mode").set_value("Partial (40%)").run()
    at.button(key="pay_btn").click().run()
    assert any("partially_paid" in s.value for s in at.success)
    at.button(key="approve_btn").click().run()            # exposure dropped: 3,600 + 6,000 <= 10,000
    assert any("Approved and invoiced" in s.value for s in at.success)
    at.button(key="deliver_down").click().run()
    assert any("dead" in w.value for w in at.warning)
    at.button(key="replay_btn").click().run()
    at.button(key="deliver_ok").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("'delivered': 2" in i.value for i in at.info)


def test_overpayment_is_rejected_in_the_ui():
    at = _app()
    _create(at)
    at.button(key="approve_btn").click().run()
    at.radio(key="pay_mode").set_value("Overpay (should fail)").run()
    at.button(key="pay_btn").click().run()
    assert any("exceeds invoice balance" in e.value for e in at.error)
