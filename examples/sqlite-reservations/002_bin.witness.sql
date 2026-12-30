-- The same product is stocked at two sites.
INSERT INTO stock (sku, warehouse, held) VALUES
    ('widget', 'north', 2),
    ('widget', 'south', 7);
