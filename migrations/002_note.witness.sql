-- A small synthetic ledger. A single order has three partial refunds.
INSERT INTO orders (id, amount_paise) VALUES (7, 50000);
INSERT INTO refunds (id, order_id, amount_paise) VALUES
    (21, 7, 1250),
    (22, 7, 1700),
    (23, 7, 2250);
