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
