-- One batch is split across three warehouses. Input order is deliberately unsorted.
INSERT INTO lots (sku, batch, warehouse, reserved) VALUES
    ('valve', 81429, 'south', 7),
    ('valve', 81429, 'west', 4),
    ('valve', 81429, 'north', 2);
