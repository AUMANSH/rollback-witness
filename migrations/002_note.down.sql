-- Keep orders in place so ON DELETE CASCADE cannot erase refunds.
ALTER TABLE orders DROP COLUMN note;
