-- A rollback must keep both the surviving tickets and the IDs already issued.
CREATE TABLE replacement (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL
);
INSERT INTO replacement SELECT id, label FROM tickets;
DROP TABLE tickets;
ALTER TABLE replacement RENAME TO tickets;
