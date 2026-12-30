-- Deliberate fault for the synthetic example
DELETE FROM refunds;
INSERT INTO refunds(id, order_id, amount_paise)
SELECT id, order_id, amount_paise FROM refunds_before;
ALTER TABLE refunds DROP COLUMN reason;
DROP TABLE refunds_before;
