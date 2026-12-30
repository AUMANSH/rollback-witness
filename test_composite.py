"""Test generated writes independently of the checker using real SQLite rows."""
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from checks import witness as rw
import report


class CompositeKeys(unittest.TestCase):
    def setUp(self):
        space = tempfile.TemporaryDirectory()
        self.addCleanup(space.cleanup)
        self.root = Path(space.name).resolve()
        self.db = shutil.copytree(report.RESERVATIONS, self.root / "sqlite")
        self.down = self.db / "002_bin.down.sql"
        self.good = "ALTER TABLE stock DROP COLUMN bin;\nDROP TABLE prior;\n"

    def put(self, filename, script):
        (self.db / filename).write_text(script, encoding="utf8")

    def check(self, exports=None):
        item, = rw.check(self.root, {"sqlite/002_bin.down.sql"}, probe=True, exports=exports)
        return item

    def independent_replay(self, command):
        with closing(sqlite3.connect(":memory:")) as con:
            for filename in ("001_stock.up.sql", "002_bin.witness.sql", "002_bin.up.sql"):
                con.executescript((self.db / filename).read_text(encoding="utf8"))
            self.assertEqual(con.execute(command).rowcount, 1)
            query = "SELECT warehouse, sku, held FROM stock ORDER BY warehouse, sku"
            live = con.execute(query).fetchall()
            con.executescript(self.down.read_text(encoding="utf8"))
            self.assertEqual(con.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            return live, con.execute(query).fetchall()

    def test_loss_only_at_the_last_key_with_identical_row_counts(self):
        self.put(self.down.name, report.STALE_STOCK + self.good)
        exports = []
        item = self.check(exports)
        self.assertEqual([r["status"] for r in item["runs"]], ["pass", "pass", "fail"])
        self.assertEqual((item["line"], item["stage"], item["probe"]["edge"]), (2, "down", "last"))
        self.assertEqual(item["rows"]["stock"], dict(before=2, after=2, removed=1, added=1))
        write, = exports
        self.assertNotIn("south", write)
        live, restored = self.independent_replay(write)
        self.assertEqual(live, [("north", "widget", 2), ("south", "widget", 8)])
        self.assertEqual(restored, [("north", "widget", 2), ("south", "widget", 7)])
        self.put(self.down.name, self.good)
        self.assertEqual(self.independent_replay(write), (live, live))

    def test_first_boundary_is_also_checked(self):
        self.put(self.down.name, report.STALE_STOCK.replace("south", "north") + self.good)
        item = self.check()
        self.assertEqual(item["status"], "fail")
        self.assertEqual(item["probe"]["edge"], "first")
        self.assertEqual(item["probes"]["tested"], 1)

    def test_repaired_example_checks_both_edits_and_deletes(self):
        self.put(self.down.name, self.good)
        item = self.check()
        self.assertEqual(item["status"], "pass")
        self.assertEqual([(r["probe"]["operation"], r["probe"]["edge"]) for r in item["runs"][1:]],
                         [("update", "first"), ("update", "last"),
                          ("delete", "first"), ("delete", "last")])
        self.assertEqual(item["probes"]["attempted"], 4)

    def test_resurrected_reservation_is_unexpected(self):
        self.put(self.down.name, """-- Restore a deleted reservation.
INSERT OR IGNORE INTO stock (warehouse,sku,held)
SELECT warehouse,sku,held FROM prior WHERE warehouse='north';
""" + self.good)
        item = self.check()
        self.assertEqual(item["status"], "fail")
        self.assertEqual(item["probe"]["operation"], "delete")
        self.assertEqual(item["issues"][0]["code"], "unexpected")

    def test_declared_order_and_three_quoted_key_columns(self):
        self.put("001_stock.up.sql", """CREATE TABLE stock (
            sku TEXT, shelf INT, "site ""code" TEXT, held INT,
            PRIMARY KEY ("site ""code", sku, shelf)) WITHOUT ROWID;""")
        self.put("002_bin.witness.sql", """INSERT INTO stock VALUES
            ('last', 2, 'A', 3), ('first', 1, 'B', 7), ('first', 2, 'B', 7);""")
        self.put("002_bin.up.sql", "ALTER TABLE stock ADD COLUMN bin TEXT;")
        self.put(self.down.name, """UPDATE stock SET held=7 WHERE shelf=2 AND "site ""code"='B';
ALTER TABLE stock DROP COLUMN bin;""")
        exports = []
        item = self.check(exports)
        self.assertEqual((item["status"], item["probe"]["edge"]), ("fail", "last"))
        self.assertIn('SELECT "site ""code", "sku", "shelf"', exports[0])

    def test_partial_null_keys_and_single_eligible_row(self):
        self.put("001_stock.up.sql", """CREATE TABLE stock
            (sku TEXT, warehouse TEXT, held INT, PRIMARY KEY(warehouse,sku));""")
        self.put("002_bin.witness.sql", """INSERT INTO stock VALUES
            ('a',NULL,2),('a',NULL,2),('a','only',3);""")
        self.put(self.down.name, self.good)
        item = self.check()
        self.assertEqual(item["status"], "pass")
        self.assertEqual(item["probes"]["tested"], 2)
        self.assertTrue(all(r["probe"]["edge"] == "first" for r in item["runs"][1:]))
        self.put("002_bin.witness.sql", "INSERT INTO stock VALUES('a',NULL,2),(NULL,'b',3);")
        self.assertEqual(self.check()["probes"]["stop"], "no eligible table")

    def test_planning_uses_only_the_existing_snapshot_with_nonadjacent_keys(self):
        # Key order is different from column order. A NULL outside the key
        # must not disqualify a row, and empty/zero keys are legitimate.
        with closing(rw.database()) as db:
            db.executescript("""
                CREATE TABLE stock (sku TEXT, note TEXT, site INT, held INT,
                                    PRIMARY KEY (site, sku));
                INSERT INTO stock VALUES
                    ('',NULL,0,1), ('PRIVATE_SENTINEL',NULL,4,3),
                    (NULL,'partial',9,2), ('x','partial',NULL,2);
            """)
            before, definitions = rw.snapshot(db), rw.schema(db)
        # The connection has already closed. Planning cannot issue another query.
        plans = list(rw.candidates(before, definitions))
        self.assertEqual([(p.operation, p.edge) for p in plans[:4]],
                         [("update", "first"), ("update", "last"),
                          ("delete", "first"), ("delete", "last")])
        for plan in plans:
            self.assertIn('SELECT "site", "sku"', plan.command)
            self.assertNotIn("PRIVATE_SENTINEL", plan.command)
            self.assertNotIn("partial", plan.command)

    def test_null_key_gaps_do_not_create_a_second_target(self):
        self.put("001_stock.up.sql", """CREATE TABLE stock
            (sku TEXT, held INT, warehouse TEXT, PRIMARY KEY(warehouse,sku));""")
        self.put("002_bin.witness.sql", """INSERT INTO stock VALUES
            (NULL,1,'x'),('y',2,NULL),('',0,'');""")
        self.put(self.down.name, self.good)
        item = self.check()
        self.assertEqual(item["status"], "pass")
        self.assertEqual(item["probes"]["planned"], 2)
        self.assertEqual(item["probes"]["tested"], 2)

    def test_full_keys_distinguish_case_even_with_column_collation(self):
        self.put("001_stock.up.sql", """CREATE TABLE stock
            (sku TEXT COLLATE NOCASE, warehouse TEXT, held INT,
             PRIMARY KEY(warehouse, sku COLLATE BINARY));""")
        self.put("002_bin.witness.sql", "INSERT INTO stock VALUES ('A','east',3),('a','east',5);")
        self.put(self.down.name, self.good)
        result = self.check()
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["probes"]["tested"], 4)
        for deletion in result["runs"][-2:]:
            self.assertEqual(deletion["rows"]["stock"]["before"], 1)

    def test_budget_still_applies_and_baseline_still_runs(self):
        self.put(self.down.name, self.good)
        with patch.object(rw, "MAX_PROBES", 1):
            item = self.check()
        self.assertEqual(item["runs"][0]["scenario"], "baseline")
        self.assertEqual(item["probes"]["stop"], "budget")
        self.assertEqual(item["probes"]["attempted"], 1)

    def test_fixture_values_are_absent_from_every_output(self):
        # Use distinctive counts so ordinary report numbers cannot hide a leak.
        self.put("002_bin.witness.sql", """INSERT INTO stock VALUES
            ('sku_PRIVATE_709','north_PRIVATE_802',8264901),
            ('sku_PRIVATE_709','south',9173052);""")
        self.put(self.down.name, report.STALE_STOCK + self.good)
        exports = []
        result = self.check(exports)
        write, = exports
        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["probe"]["edge"], "last")
        outputs = {"html": report.render([result], write), "sql": write}
        for name, flags in (("plain", []), ("ci", ["--ci"]), ("json", ["--json"])):
            case = subprocess.run([sys.executable, "-I", "-B", rw.__file__, "--all", "--probe", *flags],
                                  cwd=self.root, text=True, capture_output=True, timeout=15)
            self.assertEqual(case.returncode, 1)
            outputs[name] = case.stdout + case.stderr
        for surface, content in outputs.items():
            with self.subTest(output=surface):
                for value in ("sku_PRIVATE_709", "north_PRIVATE_802", "south",
                              "8264901", "8264902", "9173052", "9173053"):
                    self.assertNotIn(value, content)

    def test_event_details_export_and_privacy(self):
        self.put(self.down.name, report.STALE_STOCK + self.good)
        def cli(*flags):
            return subprocess.run([sys.executable, "-I", "-B", rw.__file__, "--all", "--probe", *flags],
                                  cwd=self.root, text=True, capture_output=True, timeout=15)
        ci = cli("--ci")
        machine = cli("--json", "--save-probe", "case.sql")
        for result in (ci, machine):
            self.assertEqual(result.returncode, 1)
            for literal in ("north", "south", "widget"):
                self.assertNotIn(literal, result.stdout + result.stderr)
        self.assertIn("002_bin.down.sql,line=2::probe/down", ci.stdout)
        self.assertIn("stock.held (last key) | FAIL | 1 | 1", ci.stdout)
        self.assertEqual(json.loads(machine.stdout)["results"][1]["probe"]["edge"], "last")
        self.put("002_bin.during.sql", (self.root / "case.sql").read_text(encoding="utf8"))
        self.assertEqual(rw.check(self.root)[1]["scenario"], "workload")
        self.assertEqual(rw.check(self.root)[1]["status"], "fail")

    def test_warehouse_demo_is_backed_by_two_independent_runs(self):
        results, write = report.demo(warehouse=True)
        self.assertEqual([r["status"] for r in results], ["fail", "pass"])
        self.assertEqual(results[0]["probe"]["edge"], "last")
        self.assertEqual(results[1]["probes"]["tested"], 4)
        html = report.render(results, write)
        self.assertIn("stale/sqlite-reservations/002_bin.down.sql", html)
        for literal in ("widget", "north", "south"):
            self.assertNotIn(literal, html)
        # Changing only the numeric fixture values leaves all counts, labels
        # and SQL identifiers identical. The full HTML must stay identical too.
        copy = shutil.copytree(report.RESERVATIONS, self.root / report.RESERVATIONS.name)
        (copy / "002_bin.witness.sql").write_text("""INSERT INTO stock VALUES
            ('widget','north',7264931),('widget','south',9134025);""", encoding="utf8")
        with patch.object(report, "RESERVATIONS", copy):
            self.assertEqual(html, report.render(*report.demo(warehouse=True)))


if __name__ == "__main__":
    unittest.main()
