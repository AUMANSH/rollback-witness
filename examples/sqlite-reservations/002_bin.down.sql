-- Synthetic fault. Restore pre-deployment counts at one site.
UPDATE stock SET held = (
    SELECT held FROM prior WHERE prior.warehouse = stock.warehouse AND prior.sku = stock.sku
) WHERE warehouse = 'south';
ALTER TABLE stock DROP COLUMN bin;
DROP TABLE prior;
