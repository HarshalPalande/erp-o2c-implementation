import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from app.db import connect, init_db  # noqa: E402
from app.main import app  # noqa: E402

ADMIN = {"X-API-Key": "admin-demo-key"}
SALES = {"X-API-Key": "sales-demo-key"}
FIN = {"X-API-Key": "finance-demo-key"}


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    p = tmp_path / "test.db"
    monkeypatch.setenv("ERP_DB", str(p))
    conn = connect(str(p))
    init_db(conn)
    conn.close()
    return p


@pytest.fixture
def conn(db_path):
    c = connect(str(db_path))
    yield c
    c.close()


@pytest.fixture
def client(db_path):
    app.state.mock_received = {}
    app.state.mock_fail_next = 0
    c = TestClient(app)
    c.post("/customers", headers=ADMIN, json={"code": "C1", "name": "Pune Traders", "credit_limit": 10000})
    c.post("/products", headers=ADMIN, json={"sku": "P1", "name": "Rice 25kg", "unit_price": 1000})
    return c


def make_order(client, qty=2, customer="C1"):
    r = client.post("/orders", headers=SALES, json={"customer_code": customer, "lines": [{"sku": "P1", "qty": qty}]})
    assert r.status_code == 201, r.text
    return r.json()
