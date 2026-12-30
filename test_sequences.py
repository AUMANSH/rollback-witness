"""A rollback can keep every row and silently reuse a retired ID."""
from pathlib import Path
import sqlite3
import tempfile
import unittest

from checks import witness


SCHEMA = "CREATE TABLE tickets(id INTEGER PRIMARY KEY AUTOINCREMENT, label TEXT);"
SEED = """INSERT INTO tickets(label) VALUES ('retained'), ('retired');
DELETE FROM tickets WHERE id = 2;"""
UP = "ALTER TABLE tickets ADD COLUMN note TEXT;"
REBUILD = """CREATE TABLE copy(id INTEGER PRIMARY KEY AUTOINCREMENT, label TEXT);
INSERT INTO copy SELECT id, label FROM tickets;
DROP TABLE tickets;
ALTER TABLE copy RENAME TO tickets;"""
REPAIR = "ALTER TABLE tickets DROP COLUMN note;"


class SequenceTests(unittest.TestCase):
    def run_sql(self, down=REBUILD, *, seed=SEED, up=UP, schema=SCHEMA):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "sqlite"
            root.mkdir()
            for file, src in (("1_create.up.sql", schema),
                              ("1_create.down.sql", "DROP TABLE tickets;"),
                              ("2_note.witness.sql", seed),
                              ("2_note.up.sql", up), ("2_note.down.sql", down)):
                (root / file).write_text(src, encoding="utf8")
            return witness.check(tmp)[-1]

    def test_rebuild_reuses_an_id_even_when_the_rows_match(self):
        for script, next_id in [("", 3), (UP + REBUILD, 2), (UP + REPAIR, 3)]:
            db = sqlite3.connect(":memory:")
            self.addCleanup(db.close)
            db.executescript(SCHEMA + SEED + script)
            self.assertEqual(db.execute("SELECT * FROM tickets").fetchall(), [(1, "retained")])
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertEqual(db.execute("INSERT INTO tickets(label) VALUES ('new')").lastrowid,
                             next_id)
        result = self.run_sql()
        self.assertEqual(result["rows"]["tickets"], dict(before=1, after=1, removed=0, added=0))
        self.assertEqual(result["integrity"], "ok")
        self.assertEqual(result["status"], "fail")
        self.assertEqual((result["path"], result["line"]), ("sqlite/2_note.down.sql", 3))
        self.assertEqual(result["issues"][0]["code"], "sequence_regression")
        self.assertEqual(self.run_sql(REPAIR)["status"], "pass")

    def test_recreated_table_restores_the_counter(self):
        fixed = REBUILD + "\nUPDATE sqlite_sequence SET seq=2 WHERE name='tickets';"
        self.assertEqual(self.run_sql(fixed)["status"], "pass")

    def test_retained_largest_id_already_protects_next_insert(self):
        seed = "INSERT INTO tickets(label) VALUES ('retained'), ('also retained');"
        self.assertEqual(self.run_sql(seed=seed)["status"], "pass")

    def test_advancing_the_counter_does_not_reuse_an_id(self):
        down = REPAIR + "UPDATE sqlite_sequence SET seq=3 WHERE name='tickets';"
        self.assertEqual(self.run_sql(down)["status"], "pass")

    def test_up_file_can_remove_the_counter(self):
        result = self.run_sql(REPAIR, up=UP + "\nDELETE FROM sqlite_sequence;")
        self.assertEqual((result["status"], result["stage"], result["line"]), ("fail", "up", 2))

    def test_quoted_primary_key_and_other_sequences_are_independent(self):
        init = SCHEMA.replace("id INTEGER", '"ticket no" INTEGER') + (
            "CREATE TABLE other(id INTEGER PRIMARY KEY AUTOINCREMENT);")
        seed = SEED.replace("WHERE id", 'WHERE "ticket no"') + (
            "INSERT INTO other VALUES(50);")
        result = self.run_sql(REPAIR + "\nUPDATE sqlite_sequence SET seq=1 WHERE name='tickets';",
                              seed=seed, schema=init)
        self.assertEqual(result["status"], "fail")
        self.assertEqual([i["table"] for i in result["issues"]], ["tickets"])


if __name__ == "__main__":
    unittest.main()
