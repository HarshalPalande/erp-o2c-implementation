"""Repeatability: a second customer with a different export layout runs through the same pipeline, unchanged."""
import json
from pathlib import Path

from app.db import connect, init_db
from scripts import generate_legacy, make_customer_b
from scripts.ai_field_mapper import build_spec, unresolved
from scripts.migrate_legacy import migrate

ROOT = Path(__file__).resolve().parent.parent


def _exports(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    generate_legacy.generate(a, seed=42)
    make_customer_b.main(a, b)
    return a, b


def test_unseen_headers_block_until_a_human_confirms(tmp_path):
    _, b = _exports(tmp_path)
    assert unresolved(build_spec(b, {})), "low-confidence columns must need review, not be guessed"


def test_customer_b_reconciles_exactly_like_customer_a(tmp_path):
    a, b = _exports(tmp_path)
    overrides = json.loads((ROOT / "customers" / "customer_b" / "overrides.json").read_text())
    assert unresolved(build_spec(b, overrides)) == []
    results = {}
    for name, folder, ov in (("a", a, json.loads((ROOT / "config" / "mapping_overrides.json").read_text())),
                             ("b", b, overrides)):
        conn = connect(str(tmp_path / f"{name}.db"))
        init_db(conn)
        results[name] = migrate(folder, conn, tmp_path / f"{name}.md", build_spec(folder, ov))
        conn.close()
    for key in ("orders_loaded", "orders_rejected", "checks_passed", "checks_total", "legacy_total_paise",
                "migrated_total_paise"):
        assert results["a"][key] == results["b"][key], key
    assert results["b"]["checks_passed"] == results["b"]["checks_total"]
