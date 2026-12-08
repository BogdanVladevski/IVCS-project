-- Operation Phoenix - Phoenix Shop schema and seed data
-- The shop sells managed IT services (the business the environment keeps alive).
CREATE TABLE IF NOT EXISTS products (
    id     SERIAL PRIMARY KEY,
    name   TEXT NOT NULL,
    price  NUMERIC(8, 2) NOT NULL CHECK (price >= 0)
);

CREATE TABLE IF NOT EXISTS orders (
    id          SERIAL PRIMARY KEY,
    product_id  INTEGER NOT NULL REFERENCES products(id),
    quantity    INTEGER NOT NULL CHECK (quantity > 0),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO products (name, price) VALUES
    ('Managed Backup & Restore (monthly)',            2400.00),
    ('Endpoint Protection (per device, monthly)',      350.00),
    ('Help Desk Support (per hour)',                  1500.00),
    ('Cloud VM Hosting: 2 vCPU / 4 GB RAM (monthly)', 1900.00),
    ('Network & Firewall Security Audit',             7500.00),
    ('Disaster Recovery Drill (with report)',         9000.00)
ON CONFLICT DO NOTHING;
