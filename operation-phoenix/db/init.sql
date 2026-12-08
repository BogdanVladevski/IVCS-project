-- Operation Phoenix - Phoenix Shop schema and seed data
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
    ('Kebapi (10 pcs)', 300.00),
    ('Pljeskavica',     250.00),
    ('Shopska salad',   180.00),
    ('Ayran',            60.00)
ON CONFLICT DO NOTHING;
