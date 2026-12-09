-- ERP O2C schema (SQLite). Money is stored as integer paise to avoid float rounding.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS roles (
    role        TEXT PRIMARY KEY CHECK (role IN ('admin','sales','finance')),
    description TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id       INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    role     TEXT NOT NULL REFERENCES roles(role),
    api_key  TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS customers (
    id                 INTEGER PRIMARY KEY,
    code               TEXT NOT NULL UNIQUE,
    name               TEXT NOT NULL,
    credit_limit_paise INTEGER NOT NULL DEFAULT 0 CHECK (credit_limit_paise >= 0),
    source             TEXT NOT NULL DEFAULT 'app',
    -- per-customer business rules (were constants in code before v4)
    payment_terms_days INTEGER NOT NULL DEFAULT 30 CHECK (payment_terms_days BETWEEN 0 AND 365),
    credit_policy      TEXT NOT NULL DEFAULT 'enforce' CHECK (credit_policy IN ('enforce','monitor'))
);

CREATE TABLE IF NOT EXISTS products (
    id               INTEGER PRIMARY KEY,
    sku              TEXT NOT NULL UNIQUE,
    name             TEXT NOT NULL,
    unit_price_paise INTEGER NOT NULL CHECK (unit_price_paise >= 0)
);

CREATE TABLE IF NOT EXISTS sales_orders (
    id          INTEGER PRIMARY KEY,
    order_no    TEXT NOT NULL UNIQUE,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    order_date  TEXT NOT NULL,              -- ISO yyyy-mm-dd
    status      TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft','approved','invoiced','partially_paid','paid','cancelled')),
    total_paise INTEGER NOT NULL DEFAULT 0 CHECK (total_paise >= 0),
    created_by  TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'app'  -- 'app' or 'legacy'
);
CREATE INDEX IF NOT EXISTS ix_orders_customer ON sales_orders(customer_id);
CREATE INDEX IF NOT EXISTS ix_orders_status   ON sales_orders(status);

CREATE TABLE IF NOT EXISTS order_lines (
    id               INTEGER PRIMARY KEY,
    order_id         INTEGER NOT NULL REFERENCES sales_orders(id) ON DELETE CASCADE,
    product_id       INTEGER NOT NULL REFERENCES products(id),
    qty              INTEGER NOT NULL CHECK (qty > 0),
    unit_price_paise INTEGER NOT NULL CHECK (unit_price_paise >= 0),
    line_total_paise INTEGER NOT NULL CHECK (line_total_paise >= 0)
);
CREATE INDEX IF NOT EXISTS ix_lines_order ON order_lines(order_id);

CREATE TABLE IF NOT EXISTS invoices (
    id           INTEGER PRIMARY KEY,
    invoice_no   TEXT NOT NULL UNIQUE,
    order_id     INTEGER NOT NULL UNIQUE REFERENCES sales_orders(id),
    invoice_date TEXT NOT NULL,
    due_date     TEXT NOT NULL,
    amount_paise INTEGER NOT NULL CHECK (amount_paise >= 0)
);

CREATE TABLE IF NOT EXISTS payments (
    id           INTEGER PRIMARY KEY,
    invoice_id   INTEGER NOT NULL REFERENCES invoices(id),
    amount_paise INTEGER NOT NULL CHECK (amount_paise > 0),
    paid_at      TEXT NOT NULL,
    external_ref TEXT NOT NULL UNIQUE      -- idempotency for inbound payment webhooks
);
CREATE INDEX IF NOT EXISTS ix_payments_invoice ON payments(invoice_id);

-- Outbound integration: transactional outbox + dead-letter queue
CREATE TABLE IF NOT EXISTS webhook_outbox (
    id              INTEGER PRIMARY KEY,
    event_type      TEXT NOT NULL,
    payload         TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    status          TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','delivered','dead')),
    attempts        INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT
);

CREATE TABLE IF NOT EXISTS dead_letters (
    id         INTEGER PRIMARY KEY,
    outbox_id  INTEGER NOT NULL REFERENCES webhook_outbox(id),
    event_type TEXT NOT NULL,
    payload    TEXT NOT NULL,
    error      TEXT NOT NULL,
    attempts   INTEGER NOT NULL,
    failed_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS audit_log (
    id        INTEGER PRIMARY KEY,
    entity    TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    action    TEXT NOT NULL,
    actor     TEXT NOT NULL,
    at        TEXT NOT NULL DEFAULT (datetime('now'))
);

INSERT OR IGNORE INTO roles(role, description) VALUES
    ('admin',   'Configure master data, everything else'),
    ('sales',   'Create and cancel sales orders'),
    ('finance', 'Approve orders (credit control), payments, reports');

-- One row per migration run (feeds /metrics)
CREATE TABLE IF NOT EXISTS migration_runs (
    id                   INTEGER PRIMARY KEY,
    run_at               TEXT NOT NULL DEFAULT (datetime('now')),
    orders_read          INTEGER NOT NULL,
    orders_loaded        INTEGER NOT NULL,
    orders_rejected      INTEGER NOT NULL,
    checks_passed        INTEGER NOT NULL,
    checks_total         INTEGER NOT NULL,
    legacy_total_paise   INTEGER NOT NULL,
    migrated_total_paise INTEGER NOT NULL,
    mapping_needs_review INTEGER NOT NULL DEFAULT 0
);
