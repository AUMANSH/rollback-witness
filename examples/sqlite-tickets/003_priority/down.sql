-- Deliberate fault for the synthetic ticket example.
UPDATE tickets SET label = (SELECT label FROM ticket_labels WHERE ticket_labels.id = tickets.id)
WHERE id IN (SELECT id FROM ticket_labels);
ALTER TABLE tickets DROP COLUMN priority;
DROP TABLE ticket_labels;
