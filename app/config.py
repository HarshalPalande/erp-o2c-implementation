"""Environment guard: demo credentials are fine on a laptop and a breach in production."""
import os

DEFAULTS = {
    "ERP_OUTBOUND_SECRET": "dev-outbound-secret",
    "ERP_INBOUND_SECRET": "dev-inbound-secret",
    "ERP_ADMIN_KEY": "admin-demo-key",
    "ERP_SALES_KEY": "sales-demo-key",
    "ERP_FINANCE_KEY": "finance-demo-key",
}


def production_problems(env=None) -> list[str]:
    env = os.environ if env is None else env
    return [name for name, default in DEFAULTS.items() if env.get(name, default) == default]


def assert_production_config(env=None) -> None:
    """With ERP_ENV=production, refuse to start unless every secret and key was changed."""
    env = os.environ if env is None else env
    if env.get("ERP_ENV", "dev").lower() != "production":
        return
    bad = production_problems(env)
    if bad:
        raise RuntimeError("refusing to start in production with default values for: " + ", ".join(bad))


# ---- per-customer business rules (payment terms, credit policy) ----
DEFAULT_CUSTOMER_RULES = {"payment_terms_days": 30, "credit_policy": "enforce"}
CREDIT_POLICIES = ("enforce", "monitor")


def load_customer_rules(path) -> dict:
    """Read a customer-rules file: {"defaults": {...}, "customers": {"C001": {...}}}. Missing file -> {}."""
    import json
    from pathlib import Path
    p = Path(path)
    if not p.exists():
        return {}
    cfg = json.loads(p.read_text())
    for rules in [cfg.get("defaults", {}), *cfg.get("customers", {}).values()]:
        validate_rules(rules)
    return cfg


def validate_rules(rules: dict) -> None:
    unknown = set(rules) - set(DEFAULT_CUSTOMER_RULES)
    if unknown:
        raise ValueError(f"unknown customer rule(s): {sorted(unknown)}")
    days = rules.get("payment_terms_days", 30)
    if not isinstance(days, int) or isinstance(days, bool) or not 0 <= days <= 365:
        raise ValueError(f"payment_terms_days must be an integer 0-365, got {days!r}")
    if rules.get("credit_policy", "enforce") not in CREDIT_POLICIES:
        raise ValueError(f"credit_policy must be one of {CREDIT_POLICIES}")


def rules_for(cfg: dict | None, code: str) -> dict:
    """Effective rules for one customer: built-in defaults < file defaults < that customer's entry."""
    cfg = cfg or {}
    return {**DEFAULT_CUSTOMER_RULES, **cfg.get("defaults", {}), **cfg.get("customers", {}).get(code.upper(), {})}
