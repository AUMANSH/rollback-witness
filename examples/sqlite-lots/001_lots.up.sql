-- dialect: sqlite
CREATE TABLE lots (
    sku TEXT NOT NULL,
    batch INTEGER NOT NULL,
    warehouse TEXT NOT NULL,
    reserved INTEGER NOT NULL CHECK (reserved >= 0),
    PRIMARY KEY (warehouse, sku, batch)
) WITHOUT ROWID;
