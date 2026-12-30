CREATE TABLE prior AS SELECT warehouse, sku, held FROM stock;
ALTER TABLE stock ADD COLUMN bin TEXT;
