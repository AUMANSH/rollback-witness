-- dialect: sqlite
CREATE TABLE orders(id INTEGER PRIMARY KEY);
CREATE TABLE refunds(
  id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL REFERENCES orders(id),
  amount_paise INTEGER NOT NULL CHECK(amount_paise > 0)
);
