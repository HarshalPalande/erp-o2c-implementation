"""SQLite connection helpers."""
import os
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = ROOT / "schema.sql"

# Demo API keys; override with env vars in any real environment.
DEMO_USERS = [
    ("asha.admin", "admin", os.environ.get("ERP_ADMIN_KEY", "admin-demo-key")),
    ("sam.sales", "sales", os.environ.get("ERP_SALES_KEY", "sales-demo-key")),
    ("fiona.finance", "finance", os.environ.get("ERP_FINANCE_KEY", "finance-demo-key")),
]


def db_path() -> str:
    return os.environ.get("ERP_DB", str(ROOT / "data" / "erp.db"))


def connect(path: str | None = None) -> sqlite3.Connection:
    p = path or db_path()
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA.read_text())
    conn.executemany(
        "INSERT OR IGNORE INTO users(username, role, api_key) VALUES (?,?,?)", DEMO_USERS
    )
    conn.commit()


def to_paise(rupees: float) -> int:
    return int(round(rupees * 100))


def to_rupees(paise: int) -> float:
    return round(paise / 100, 2)
