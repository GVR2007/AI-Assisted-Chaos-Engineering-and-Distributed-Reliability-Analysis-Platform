-- Schema for the demo-app Postgres.
--
-- This database belongs to the demo application only. The platform's own
-- Postgres is a different container with different credentials, and nothing
-- here is shared with it.

CREATE TABLE IF NOT EXISTS stock (
    sku         TEXT PRIMARY KEY,
    quantity    INTEGER NOT NULL CHECK (quantity >= 0),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS orders (
    order_id      TEXT PRIMARY KEY,
    sku           TEXT NOT NULL,
    quantity      INTEGER NOT NULL CHECK (quantity > 0),
    amount_cents  INTEGER NOT NULL CHECK (amount_cents >= 0),
    -- The trace that created the row, so a run's evidence links to its orders.
    trace_id      TEXT NOT NULL DEFAULT '',
    -- What became of this order's payment: pending until the publish has been
    -- attempted, then queued, unqueued or unknown. An order whose payment
    -- never reached the broker is findable by this column alone, which is
    -- what lets the outbox sweep recover it.
    payment_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (payment_status IN ('pending', 'queued', 'unqueued', 'unknown')),
    -- One checkout, one row, however many times the gateway retries it. The
    -- gateway mints this once per checkout and sends it with both attempts;
    -- without it a 2.5s database delay produced two orders and two payments
    -- for a checkout the client was told had failed.
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS payments (
    order_id      TEXT PRIMARY KEY,
    amount_cents  INTEGER NOT NULL CHECK (amount_cents >= 0),
    status        TEXT NOT NULL,
    trace_id      TEXT NOT NULL DEFAULT '',
    settled_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS orders_trace_id_idx ON orders (trace_id);
-- The outbox sweep reads only the unsettled ones, which are the rare case.
CREATE INDEX IF NOT EXISTS orders_unsettled_payment_idx ON orders (created_at)
    WHERE payment_status <> 'queued';
CREATE INDEX IF NOT EXISTS payments_trace_id_idx ON payments (trace_id);

INSERT INTO stock (sku, quantity) VALUES
    ('demo-widget', 500),
    ('demo-gadget', 250),
    ('demo-sprocket', 75)
ON CONFLICT (sku) DO NOTHING;
