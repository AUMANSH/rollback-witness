"""Regression and installation tests for the rollback explorer."""
from contextlib import closing, redirect_stdout
import io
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
import setup_checks


class Explorer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.db = self.root / "sqlite"
        self.db.mkdir()
        self.create()

    def put(self, path, sql):
        file = self.db / path
        file.parent.mkdir(exist_ok=True)
        file.write_text(sql, encoding="utf8")
        return file

    def create(self, schema="CREATE TABLE stock(id INTEGER PRIMARY KEY, held INT);",
               seed="INSERT INTO stock VALUES(8,3);", up="ALTER TABLE stock ADD bin TEXT;",
               down="ALTER TABLE stock DROP COLUMN bin;"):
        self.put("01_stock/up.sql", schema)
        self.put("01_stock/down.sql", "DROP TABLE stock;")
        self.put("02_bin/witness.sql", seed)
        self.put("02_bin/up.sql", up)
        self.put("02_bin/down.sql", down)

    def check(self, *, probe=True, exports=None):
        result, = rw.check(self.root, {"sqlite/02_bin/down.sql"}, probe=probe, exports=exports)
        return result

    def cli(self, *args, file=rw.__file__):
        return subprocess.run([sys.executable, "-I", "-B", str(file), "--all", *args],
                              capture_output=True, text=True, cwd=self.root, timeout=20)

    def test_folder_fixture_and_workload_keep_real_file_lines(self):
        self.put("02_bin/during.sql", "UPDATE stock SET held=4;")
        self.put("02_bin/down.sql", "-- stale reservation\nUPDATE stock SET held=3;\n"
                                    "ALTER TABLE stock DROP COLUMN bin;")
        item = self.check()
        self.assertEqual(item["status"], "fail")
        self.assertEqual((item["scenario"], item["migration"]), ("workload", "sqlite/02_bin"))
        self.assertEqual((item["path"], item["line"]), ("sqlite/02_bin/down.sql", 2))
        self.assertEqual(item["probes"]["attempted"], 0)

    def test_mixed_layout_and_timestamp_version_order(self):
        self.put("2026-12-28-160500_center/up.sql", "ALTER TABLE stock ADD center TEXT;")
        self.put("2026-12-28-160500_center/down.sql", "ALTER TABLE stock DROP COLUMN center;")
        self.put("20261229160501_name.up.sql", "ALTER TABLE stock RENAME COLUMN center TO location;")
        self.put("20261229160501_name.down.sql", "ALTER TABLE stock RENAME COLUMN location TO center;")
        items = rw.check(self.root, {"sqlite/02_bin/up.sql"})
        self.assertEqual([v["version"] for v in items],
                         ["02_bin", "2026-12-28-160500_center", "20261229160501_name"])
        self.assertTrue(all(v["status"] == "pass" for v in items))
        self.put("02_bin/during.sql", "UPDATE stock SET held=held+1;")
        self.assertEqual(len(rw.check(self.root, {"sqlite/02_bin/during.sql"})), 1)

    def test_folder_conflicts_and_deleted_files(self):
        dup = self.put("2_other.up.sql", "SELECT 1;")
        with self.assertRaisesRegex(rw.Problem, "Duplicate"):
            rw.check(self.root)
        dup.unlink()
        (self.db / "02_bin/down.sql").unlink()
        with self.assertRaisesRegex(rw.Problem, "removed"):
            self.check()
        self.put("02_bin.down.sql", "SELECT 1;")
        with self.assertRaisesRegex(rw.Problem, "mismatched"):
            rw.check(self.root)

    def test_independent_projects_and_unmarked_dialects(self):
        other = self.root / "postgres"
        shutil.copytree(self.db, other)
        (other / "01_stock/up.sql").write_text("CREATE EXTENSION citext;", encoding="utf8")
        self.assertEqual(len(rw.check(self.root)), 2)
        shutil.copytree(self.db, self.root / "sqlite2")
        self.assertEqual(len(rw.check(self.root)), 4)
        self.assertEqual(rw.check(self.root, {"README.md"}, probe=True), [])

    def test_finds_only_write_loss_and_proves_it_independently(self):
        self.put("02_bin/down.sql", "-- Stale application state.\nUPDATE stock SET held=3;\n"
                                    "ALTER TABLE stock DROP COLUMN bin;")
        self.assertEqual(self.check(probe=False)["status"], "pass")
        writes = []
        item = self.check(exports=writes)
        self.assertEqual((item["status"], item["scenario"], item["line"]), ("fail", "probe", 2))
        self.assertEqual(item["probe"], dict(operation="update", table="stock", column="held"))
        self.assertEqual(item["rows"]["stock"], dict(before=1, after=1, removed=1, added=1))
        self.assertEqual(len(writes), 1)
        with closing(sqlite3.connect(":memory:")) as db:
            for path in ("01_stock/up.sql", "02_bin/witness.sql", "02_bin/up.sql"):
                db.executescript((self.db / path).read_text())
            db.execute(writes[0])
            self.assertEqual(db.execute("SELECT held FROM stock").fetchone(), (4,))
            db.executescript((self.db / "02_bin/down.sql").read_text())
            self.assertEqual(db.execute("SELECT held FROM stock").fetchone(), (3,))

    def test_deterministic_probe_and_non_destructive_export(self):
        self.put("02_bin/down.sql", "DELETE FROM stock WHERE id>8; ALTER TABLE stock DROP COLUMN bin;")
        first = self.cli("--save-probe", "repro.sql", "--json")
        self.assertEqual(first.returncode, 1)
        self.assertEqual(json.loads(first.stdout)["results"][1]["probe"]["operation"], "insert")
        output = self.root / "repro.sql"
        statement = output.read_text(encoding="utf8")
        self.assertTrue(statement.startswith("INSERT INTO"))
        self.assertNotIn(statement, first.stdout)
        self.assertEqual(self.cli("--save-probe", "repro.sql").returncode, 2)
        self.assertEqual(statement, output.read_text(encoding="utf8"))
        self.assertEqual(self.cli("--probe", "--json").stdout, first.stdout)
        self.put("02_bin/during.sql", statement)
        self.assertEqual(self.check(probe=False)["status"], "fail")
        self.create()
        self.assertEqual(self.cli("--save-probe", "none.sql").returncode, 0)
        self.assertFalse((self.root / "none.sql").exists())

    def test_restored_deleted_row_is_a_finding(self):
        self.put("02_bin/down.sql", "INSERT OR IGNORE INTO stock(id,held) VALUES(8,3); "
                                    "ALTER TABLE stock DROP COLUMN bin;")
        item = self.check()
        self.assertEqual(item["probe"]["operation"], "delete")
        self.assertEqual(item["issues"][0]["code"], "unexpected")

    def test_constraint_and_no_op_are_never_counted_as_tested(self):
        self.create(schema="CREATE TABLE stock(id INTEGER PRIMARY KEY, held INT UNIQUE CHECK(held=3), tag TEXT);",
                    seed="INSERT INTO stock VALUES(8,3,NULL);")
        summary = self.check()["probes"]
        self.assertEqual((summary["rejected"], summary["unchanged"], summary["tested"]), (2, 1, 1))
        self.assertEqual(summary["attempted"], 4)

    def test_no_primary_key_and_changed_units_are_not_guessed(self):
        self.create(schema="CREATE TABLE stock(id INT, held INT);")
        self.assertEqual(self.check()["probes"]["stop"], "no eligible table")
        self.create(up="UPDATE stock SET held=held*2;", down="UPDATE stock SET held=held/2;")
        self.assertEqual(self.check()["probes"]["attempted"], 0)

    def test_replay_limits_do_not_skip_the_baseline(self):
        with patch.object(rw, "MAX_PROBES", 1):
            item = self.check()
            self.assertEqual(item["probes"]["stop"], "budget")
            self.assertEqual(item["probes"]["attempted"], 1)
        with patch.object(rw, "MAX_PROBES_TOTAL", 0):
            item = self.check()
            self.assertEqual(item["probes"]["attempted"], 0)
            self.assertEqual(item["runs"][0]["status"], "pass")

    def test_quoted_names_private_data_and_ci_annotation(self):
        self.create(schema='CREATE TABLE stock(id INTEGER PRIMARY KEY, "unit ""key" TEXT);',
                    seed="""INSERT INTO stock VALUES(8,'PRIVATE_SENTINEL');""",
                    down="""-- reset
UPDATE stock SET "unit ""key"='PRIVATE_SENTINEL'; ALTER TABLE stock DROP COLUMN bin;""")
        cli = self.cli("--ci", "--probe")
        self.assertEqual(cli.returncode, 1)
        self.assertIn("::error file=sqlite/02_bin/down.sql,line=2::probe/down", cli.stdout)
        self.assertNotIn("PRIVATE_SENTINEL", cli.stdout + cli.stderr)
        self.assertNotIn("PRIVATE_SENTINEL", report.render([self.check()]))

    def test_installed_check_uses_both_enhancements(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(setup_checks.install(self.root), 2)
        self.assertIn("--probe", (self.root / ".chainguard/ci.yaml").read_text())
        self.put("02_bin/down.sql", "UPDATE stock SET held=3; ALTER TABLE stock DROP COLUMN bin;")
        script = self.root / "checks/witness.py"
        self.assertEqual(self.cli("--ci", "--probe", file=script).returncode, 1)
        self.create()
        self.assertEqual(self.cli("--ci", "--probe", file=script).returncode, 0)

    def test_report_demo_checks_both_real_revisions(self):
        results, statement = report.demo()
        self.assertEqual([r["status"] for r in results], ["fail", "pass"])
        self.assertEqual(results[0]["rows"]["tickets"], dict(before=2, after=2, removed=1, added=1))
        self.assertIn('UPDATE "tickets"', statement)
        self.assertIn("stale/sqlite-tickets/003_priority/down.sql", report.render(results, statement))

    def test_report_escapes_embedded_html_and_refuses_overwrite(self):
        marker = "</script><img src=x onerror=alert(1)>"
        self.assertNotIn(marker, report.render([{"migration": marker}]))
        report_file = self.root / "offline.html"
        def generate():
            return subprocess.run([sys.executable, "-B", report.__file__, str(self.root),
                                   "--output", str(report_file)], capture_output=True, timeout=15)
        self.assertEqual(generate().returncode, 0)
        original = report_file.read_bytes()
        self.assertIn(b"sqlite/02_bin", original)
        self.assertEqual(generate().returncode, 2)
        self.assertEqual(report_file.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
