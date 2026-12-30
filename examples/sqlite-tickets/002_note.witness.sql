-- Ticket 2 was issued, then retired. External references may still exist.
INSERT INTO tickets(label) VALUES ('open'), ('retired');
DELETE FROM tickets WHERE id = 2;
