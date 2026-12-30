-- Rebuild orders without note. All three linked refunds must survive.
CREATE TABLE replacement (
    id INTEGER PRIMARY KEY,
    amount_paise INTEGER NOT NULL CHECK (amount_paise > 0)
);
INSERT INTO replacement SELECT id, amount_paise FROM orders;
DROP TABLE orders;
ALTER TABLE replacement RENAME TO orders;

