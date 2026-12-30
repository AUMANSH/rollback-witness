"""Application writes between an SQLite deployment and its rollback."""
import contextlib
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from checks import witness as rw
from setup_checks import install


SCHEMA = """CREATE TABLE orders(id INTEGER PRIMARY KEY);
CREATE TABLE refunds(id INTEGER PRIMARY KEY, order_id INTEGER REFERENCES orders(id),
                     amount_paise INTEGER NOT NULL CHECK(amount_paise > 0));"""
SEED = """INSERT INTO orders VALUES (7),(8);
INSERT INTO refunds VALUES (21,7,1250),(22,7,1700),(23,7,2250);"""
UP = """CREATE TABLE previous AS SELECT * FROM refunds;
ALTER TABLE refunds ADD COLUMN reason TEXT;"""
FIX = "ALTER TABLE refunds DROP COLUMN reason; DROP TABLE previous;"
STALE = """-- Deliberately replay stale rows.
DELETE FROM refunds;
INSERT INTO refunds(id,order_id,amount_paise) SELECT * FROM previous;
""" + FIX
WRITES = {
    "idle": "-- No traffic.",
    "insert": "INSERT INTO refunds(id,order_id,amount_paise) VALUES (24,7,12500);",
    "update": "UPDATE refunds SET amount_paise=2200 WHERE id=22;",
    "delete": "DELETE FROM refunds WHERE id=23;",
    "reassign": "UPDATE refunds SET order_id=8 WHERE id=21;",
}


class Workloads(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.migrations = self.root / "sqlite"
        self.migrations.mkdir()
        self.files()

    def put(self, name, text):
        (self.migrations / name).write_text(text, encoding="utf-8")

    def files(self, schema=SCHEMA, seed=SEED, up=UP, during=WRITES["insert"], down=FIX):
        for name, value in (("1_base.up.sql", schema), ("1_base.down.sql", "SELECT 1;"),
                            ("2_release.witness.sql", seed), ("2_release.up.sql", up),
                            ("2_release.during.sql", during), ("2_release.down.sql", down)):
            self.put(name, value)

    def target(self):
        result, = rw.check(self.root, {"sqlite/2_release.during.sql"})
        return result

    def cli(self, *args):
        return subprocess.run([sys.executable, "-I", "-B", str(Path(rw.__file__).resolve()), *args],
                              cwd=self.root, text=True, capture_output=True, timeout=15)

    def test_eleven_refund_cases_against_independent_sqlite(self):
        cases = [(event, change, down) for event, change in WRITES.items() for down in (FIX, STALE)]
        cases.append(("existing", WRITES["idle"], "DELETE FROM refunds WHERE id=23;" + FIX))
        for event, change, down in cases:
            with self.subTest(event=event, rollback=down):
                with contextlib.closing(sqlite3.connect(":memory:")) as db:
                    db.executescript("PRAGMA foreign_keys=ON;\n" + SCHEMA + SEED + UP + change)
                    query = "SELECT id,order_id,amount_paise FROM refunds ORDER BY id"
                    expected = db.execute(query).fetchall()
                    db.executescript(down)
                    actual = db.execute(query).fetchall()
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                    self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.files(during=change, down=down)
                result = self.target()
                baseline, workload = result["runs"]
                self.assertEqual(baseline["status"], "fail" if event == "existing" else "pass")
                self.assertEqual(workload["status"], "pass" if expected == actual else "fail")
                self.assertEqual(result["status"], workload["status"])
                self.assertEqual(workload["rows"]["refunds"], {
                    "before": len(expected), "after": len(actual),
                    "removed": len(set(expected) - set(actual)),
                    "added": len(set(actual) - set(expected))})
                if down == STALE and event != "idle":
                    self.assertEqual((result["scenario"], result["line"], result["stage"]),
                                     ("workload", 2, "down"))
                    reason = {"insert": "missing", "delete": "unexpected"}.get(event, "row_change")
                    self.assertEqual(result["issues"][0]["code"], reason)

    def test_workload_cannot_mask_original_loss(self):
        self.files(during="DELETE FROM refunds;", down="DELETE FROM refunds;" + FIX)
        result = self.target()
        self.assertEqual([r["status"] for r in result["runs"]], ["fail", "pass"])
        self.assertEqual((result["scenario"], result["status"]), ("baseline", "fail"))

    def test_quiet_path_has_only_one_database(self):
        with mock.patch.object(rw, "database", wraps=rw.database) as connect:
            self.target()
            self.assertEqual(connect.call_count, 2)
            (self.migrations / "2_release.during.sql").unlink()
            item, = rw.check(self.root, {"sqlite/2_release.up.sql"})
            self.assertEqual(connect.call_count, 3)
            self.assertNotIn("runs", item)

    def test_renamed_column_is_incomplete_even_when_restored(self):
        self.files(up="ALTER TABLE refunds RENAME COLUMN order_id TO parent;",
                   during="UPDATE refunds SET parent=8;",
                   down="ALTER TABLE refunds RENAME COLUMN parent TO order_id;")
        result = self.target()
        self.assertEqual(result["runs"][0]["status"], "pass")
        self.assertEqual((result["status"], result["stage"]), ("error", "up"))
        self.assertEqual(result["issues"][0]["code"], "incomplete")

    def test_reversible_unit_conversion_requires_a_mapping(self):
        self.files(up="UPDATE refunds SET amount_paise=amount_paise*100;",
                   during="UPDATE refunds SET amount_paise=220000 WHERE id=22;",
                   down="UPDATE refunds SET amount_paise=amount_paise/100;")
        item = self.target()
        self.assertEqual([r["status"] for r in item["runs"]], ["pass", "error"])
        self.assertEqual(item["stage"], "up")
        self.assertIn("translate", item["issues"][0]["message"])

    def test_temp_shadow_is_incomplete(self):
        self.files(up="CREATE TEMP TABLE refunds AS SELECT * FROM main.refunds;",
                   down="DROP TABLE temp.refunds;")
        item = self.target()
        self.assertEqual((item["status"], item["stage"]), ("error", "up"))
        self.assertIn("temporary", item["issues"][0]["message"])

    def test_invalid_workloads_are_not_success(self):
        for sql in ("CREATE TABLE x(q);", "DROP TABLE orders;", "PRAGMA foreign_keys=OFF;",
                    "ATTACH DATABASE ':memory:' AS extra;", "SELECT 1;", "BEGIN;",
                    "DELETE FROM invalid;", "UPDATE refunds SET order_id=99;",
                    "INSERT INTO refunds(id) VALUES(24);", "CREATE TEMP TABLE t(x);"):
            with self.subTest(sql=sql):
                self.files(during="/* multiline\ncomment */\n" + sql)
                item = self.target()
                self.assertEqual((item["status"], item["stage"], item["line"]),
                                 ("error", "during", 3))
                self.assertEqual(item["path"], "sqlite/2_release.during.sql")
                self.assertEqual(item["runs"][0]["status"], "pass")

    def test_complete_transaction_and_trigger(self):
        self.files(up=UP + """CREATE TRIGGER refund_change AFTER UPDATE OF reason ON refunds
                              BEGIN UPDATE refunds SET amount_paise=2300 WHERE id=new.id; END;""",
                   during="BEGIN; UPDATE refunds SET reason='one;two' WHERE id=21; COMMIT;",
                   down="DROP TRIGGER refund_change; " + STALE)
        self.assertEqual(self.target()["issues"][0]["code"], "row_change")

    def test_typed_duplicates_and_nulls(self):
        self.files(schema="CREATE TABLE bag(x);", seed="INSERT INTO bag VALUES(NULL);",
                   up="ALTER TABLE bag ADD COLUMN note TEXT;",
                   during="INSERT INTO bag(x) VALUES(NULL),(1),(1.0),(X'31');",
                   down="DELETE FROM bag WHERE rowid=2 OR typeof(x)='real'; ALTER TABLE bag DROP COLUMN note;")
        self.assertEqual(self.target()["rows"]["bag"], dict(before=5, after=3, removed=2, added=0))

    def test_temporary_row_loss_during_down_is_allowed(self):
        self.files(down="CREATE TABLE current AS SELECT * FROM refunds; DELETE FROM refunds; "
                        "INSERT INTO refunds SELECT * FROM current; DROP TABLE current;" + FIX)
        self.assertEqual(self.target()["status"], "pass")

    def test_counter_advanced_and_retired_inside_workload(self):
        self.files(schema="CREATE TABLE t(id INTEGER PRIMARY KEY AUTOINCREMENT);",
                   seed="INSERT INTO t VALUES(1);", up="ALTER TABLE t ADD x;",
                   during="INSERT INTO t DEFAULT VALUES; DELETE FROM t WHERE id=2;",
                   down="DELETE FROM sqlite_sequence; ALTER TABLE t DROP COLUMN x;")
        result = self.target()
        self.assertEqual(result["runs"][0]["status"], "pass")
        self.assertEqual(result["issues"][0]["code"], "sequence_regression")
        self.put("2_release.during.sql", "DELETE FROM sqlite_sequence;")
        self.assertEqual(self.target()["status"], "error")

    def test_statement_budget(self):
        self.put("2_release.during.sql", "UPDATE refunds SET order_id=7;\n" * rw.MAX_STEPS)
        item = self.target()
        self.assertEqual((item["status"], item["stage"]), ("error", "during"))
        self.assertIn("statement limit", item["issues"][0]["message"])

    def test_orphan_duplicate_and_mismatched_workloads(self):
        for name, message in (("3_missing.during.sql", "matching"), ("02_bad.during.sql", "Duplicate")):
            self.put(name, "DELETE FROM refunds;")
            with self.assertRaisesRegex(rw.Problem, message):
                rw.check(self.root)
            (self.migrations / name).unlink()
        (self.migrations / "2_release.during.sql").rename(self.migrations / "2_other.during.sql")
        with self.assertRaisesRegex(rw.Problem, "mismatched"):
            rw.check(self.root)

    def test_workload_edit_does_not_replay_later_versions(self):
        self.put("3_next.up.sql", "SELECT 1;")
        self.put("3_next.down.sql", "SELECT 1;")
        self.assertEqual(self.target()["version"], "2_release")
        self.assertEqual(len(rw.check(self.root, {"sqlite/2_release.up.sql"})), 2)
        (self.migrations / "2_release.during.sql").unlink()
        with self.assertRaisesRegex(rw.Problem, "removed"):
            self.target()

    def test_json_and_ci_redaction_with_multiple_projects(self):
        for name in ("sqlite", "sqlite_2"):
            self.migrations = self.root / name
            self.migrations.mkdir(exist_ok=True)
            self.files(during=WRITES["insert"] + "UPDATE refunds SET reason='PRIVATE_SENTINEL';",
                       down=STALE)
        ci = self.cli("--all", "--ci")
        machine = self.cli("--all", "--json")
        for run in (ci, machine):
            self.assertEqual(run.returncode, 1)
            self.assertNotIn("PRIVATE_SENTINEL", run.stdout + run.stderr)
            self.assertNotIn("12500", run.stdout + run.stderr)
        for name in ("sqlite", "sqlite_2"):
            self.assertIn(f"::error file={name}/2_release.down.sql,line=2::workload/down", ci.stdout)
            self.assertIn(f"`{name}/2_release` | workload | FAIL | 1 | 0", ci.stdout)
            summary = ci.stdout.split("::sandbox-summary::", 1)[1]
            self.assertIn(f"`{name}/2_release.down.sql:2` refunds: 1 row(s) missing", summary)
        data = json.loads(machine.stdout)
        self.assertEqual((data["format"], data["checked"]), (1, 4))
        self.assertEqual(data["results"][1]["runs"][1]["issues"][0]["scenario"], "workload")
        self.put("2_release.during.sql", "INSERT INTO refunds VALUES('PRIVATE_SENTINEL');")
        bad = self.cli("--json", "--all")
        self.assertEqual(bad.returncode, 2)
        self.assertNotIn("PRIVATE_SENTINEL", bad.stdout + bad.stderr)


class InstalledCheck(unittest.TestCase):
    def test_inventory_reservations_on_an_unrelated_git_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "warehouse"
            folder.mkdir()
            def git(*args):
                return subprocess.check_output(["git", "-c", "user.name=Test",
                    "-c", "user.email=test@example.invalid", *args], cwd=root,
                    stderr=subprocess.STDOUT, text=True, timeout=15).strip()

            def save(filename, sql):
                (folder / filename).write_text(sql, encoding="utf8")

            def run(base):
                return subprocess.run([sys.executable, "-I", "-B", "checks/witness.py", "--ci"],
                                      cwd=root, env={**os.environ, "CHAINGUARD_BASE_REVISION": base},
                                      capture_output=True, text=True, timeout=20)

            git("init", "-q", "-b", "main")
            self.assertEqual(install(root), 2)
            save("01_stock.up.sql", "-- dialect: sqlite\nCREATE TABLE stock(sku TEXT PRIMARY KEY, held INT);")
            save("01_stock.down.sql", "DROP TABLE stock;")
            save("02_bin.witness.sql", "INSERT INTO stock VALUES('fruit',2);")
            save("02_bin.up.sql", "ALTER TABLE stock ADD COLUMN bin TEXT;")
            save("02_bin.down.sql", "UPDATE stock SET held=2; ALTER TABLE stock DROP COLUMN bin;")
            git("add", ".")
            git("commit", "-qm", "Seed existing reservations")
            base = git("rev-parse", "HEAD")
            save("notes.md", "Warehouse")
            git("add", ".")
            git("commit", "-qm", "Notes")
            empty = run(base)
            self.assertEqual((empty.returncode, empty.stdout, empty.stderr), (0, "", ""))
            save("02_bin.during.sql", "UPDATE stock SET held=held+1;")
            git("add", ".")
            git("commit", "-qm", "Reserve during the upgrade")
            failure = run(base)
            self.assertEqual(failure.returncode, 1)
            self.assertIn("warehouse/02_bin.down.sql,line=1::workload/down", failure.stdout)
            save("02_bin.down.sql", "ALTER TABLE stock DROP COLUMN bin;")
            git("commit", "-qam", "Retain reservations")
            fixed = run(base)
            self.assertEqual(fixed.returncode, 0)
            self.assertIn("workload | PASS", fixed.stdout)


if __name__ == "__main__":
    unittest.main()
