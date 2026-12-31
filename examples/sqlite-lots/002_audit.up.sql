CREATE TABLE audit_start AS SELECT warehouse, sku, batch, reserved FROM lots;
ALTER TABLE lots ADD COLUMN audit_note TEXT;
