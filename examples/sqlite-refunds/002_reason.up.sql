CREATE TABLE refunds_before AS SELECT id, order_id, amount_paise FROM refunds;
ALTER TABLE refunds ADD COLUMN reason TEXT;
