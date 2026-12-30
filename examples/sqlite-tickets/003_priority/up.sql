-- Keep the old labels available while the new ticket view is live.
CREATE TABLE ticket_labels AS SELECT id, label FROM tickets;
ALTER TABLE tickets ADD COLUMN priority INTEGER NOT NULL DEFAULT 0;
