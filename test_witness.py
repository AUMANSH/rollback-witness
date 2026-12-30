"""Behavioral and integration tests. Run python -B -m unittest -v."""
from pathlib import Path
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
CLI = ROOT / "checks" / "witness.py"
spec = importlib.util.spec_from_file_location("witness", CLI)
rw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rw)

BAD_DOWN = """-- Rebuilding the parent silently deletes its children.
CREATE TABLE replacement (
    id INTEGER PRIMARY KEY,
    amount_paise INTEGER NOT NULL CHECK (amount_paise > 0)
);
INSERT INTO replacement SELECT id, amount_paise FROM orders;
DROP TABLE orders;
ALTER TABLE replacement RENAME TO orders;
"""


class WitnessTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "sqlite"
        self.folder.mkdir()

    def write(self, name, content):
        (self.folder / name).write_text(content, encoding="utf8")

    def fixture(self, down="ALTER TABLE products DROP COLUMN extra;",
                up="ALTER TABLE products ADD COLUMN extra INT;", seed=None):
        self.write("1_initial.up.sql", "CREATE TABLE products(id INTEGER PRIMARY KEY, tag TEXT);")
        self.write("1_initial.down.sql", "DROP TABLE products;")
        self.write("2_extra.up.sql", up)
        self.write("2_extra.down.sql", down)
        if seed is not None:
            self.write("2_extra.witness.sql", seed)

    def result(self):
        return rw.check(self.root)[-1]

    def run_cli(self, *args, base="", cli=CLI):
        env = os.environ.copy()
        env["CHAINGUARD_BASE_REVISION"] = base
        return subprocess.run([sys.executable, "-I", "-B", str(cli), *args],
                              cwd=self.root, env=env, capture_output=True, text=True, timeout=20)

    def ledger(self):
        shutil.copytree(ROOT / "migrations", self.folder, dirs_exist_ok=True)
        self.write("002_note.down.sql", BAD_DOWN)

    def test_cascade_reproduced_with_healthy_schema_and_integrity(self):
        self.ledger()
        r = self.result()
        self.assertEqual(r["status"], "fail")
        self.assertEqual(r["integrity"], "ok")
        self.assertEqual(r["rows"]["refunds"], dict(before=3, after=0, removed=3, added=0))
        self.assertEqual(len(r["issues"]), 1)
        self.assertEqual(r["line"], 7)
        self.assertIn("cascading", r["issues"][0]["message"])
        self.write("002_note.down.sql", "ALTER TABLE orders DROP COLUMN note;")
        r = self.result()
        self.assertEqual(r["status"], "pass")
        self.assertEqual(r["rows"]["refunds"]["after"], 3)

    def test_generate_relational_rows_without_fixture(self):
        self.ledger()
        (self.folder / "002_note.witness.sql").unlink()
        self.assertEqual(self.result()["rows"]["refunds"]["removed"], 2)

    def test_refund_order_swap_with_unchanged_totals(self):
        schema = (ROOT / "migrations" / "001_ledger.up.sql").read_text(encoding="utf8")
        self.write("1_ledger.up.sql", schema)
        self.write("1_ledger.down.sql", "DROP TABLE refunds; DROP TABLE orders;")
        seed = """INSERT INTO orders VALUES (7, 50000), (8, 60000);
INSERT INTO refunds VALUES (21, 7, 1250), (22, 8, 1700);"""
        up = "ALTER TABLE orders ADD COLUMN note TEXT;"
        repair = "ALTER TABLE orders DROP COLUMN note;"
        faulty = ("-- Both new parent IDs are valid.\n"
                  "UPDATE refunds SET order_id = CASE order_id WHEN 7 THEN 8 ELSE 7 END;\n"
                  + repair)
        self.write("2_note.witness.sql", seed)
        self.write("2_note.up.sql", up)
        self.write("2_note.down.sql", faulty)

        # Independently verify why a count, total and foreign-key audit would pass.
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript(schema + "\n" + seed)
        audit = "SELECT count(*), sum(amount_paise) FROM refunds"
        self.assertEqual(db.execute(audit).fetchone(), (2, 2950))
        db.executescript(up + "\n" + faulty)
        self.assertEqual(db.execute(audit).fetchone(), (2, 2950))
        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(db.execute("SELECT id, order_id FROM refunds ORDER BY id").fetchall(),
                         [(21, 8), (22, 7)])

        broken = self.result()
        self.assertEqual((broken["status"], broken["integrity"]), ("fail", "ok"))
        self.assertEqual(broken["rows"]["orders"], dict(before=2, after=2, removed=0, added=0))
        self.assertEqual(broken["rows"]["refunds"], dict(before=2, after=2, removed=2, added=2))
        self.assertEqual((broken["path"], broken["stage"], broken["line"]),
                         ("sqlite/2_note.down.sql", "down", 2))
        self.write("2_note.down.sql", repair)
        fixed = self.result()
        self.assertEqual(fixed["status"], "pass")
        self.assertEqual(fixed["rows"]["refunds"], dict(before=2, after=2, removed=0, added=0))

    def test_clean_column_round_trip(self):
        self.fixture()
        self.assertEqual(self.result()["status"], "pass")

    def test_silent_cell_change_same_count(self):
        self.fixture(down="UPDATE products SET tag='x'; ALTER TABLE products DROP COLUMN extra;")
        r = self.result()
        self.assertEqual(r["status"], "fail")
        self.assertEqual(r["rows"]["products"], dict(before=2, after=2, removed=2, added=2))

    def test_duplicate_row_loss_and_null(self):
        self.write("1_bag.up.sql", "CREATE TABLE bag(x);")
        self.write("1_bag.down.sql", "DROP TABLE bag;")
        self.write("2_dedupe.witness.sql", "INSERT INTO bag VALUES(NULL),(NULL),(X'AA');")
        self.write("2_dedupe.up.sql", "DELETE FROM bag WHERE rowid=2;")
        self.write("2_dedupe.down.sql", "SELECT 1;")
        r = self.result()
        self.assertEqual(r["rows"]["bag"]["removed"], 1)
        self.assertEqual(r["stage"], "up")

    def test_storage_class_change(self):
        self.fixture(up="UPDATE products SET tag=CAST(tag AS BLOB);", down="SELECT 1;")
        self.assertEqual(self.result()["status"], "fail")

    def test_index_drift(self):
        self.fixture(up="CREATE INDEX ix ON products(tag);", down="SELECT 1;")
        self.assertIn("Schema drift", self.result()["issues"][0]["message"])

    def test_transient_drop_and_restore(self):
        self.fixture(up="CREATE TABLE backup AS SELECT * FROM products; DELETE FROM products;",
                     down="INSERT INTO products SELECT * FROM backup ORDER BY id DESC; DROP TABLE backup;")
        self.assertEqual(self.result()["status"], "pass")

    def test_trigger_and_semicolon_in_string(self):
        self.fixture(up="""CREATE TRIGGER tr AFTER INSERT ON products BEGIN
            UPDATE products SET tag='a;b' WHERE id=new.id;
            SELECT 1;
            END;""", down="DROP TRIGGER tr;")
        self.assertEqual(self.result()["status"], "pass")

    def test_file_line_and_no_values_in_ci(self):
        self.fixture(down="-- a comment\n\nDELETE FROM products;\nALTER TABLE products DROP COLUMN extra;",
                     seed="INSERT INTO products VALUES (1, 'SYNTHETIC_PRIVATE_SENTINEL');")
        p = self.run_cli("--ci")
        self.assertEqual(p.returncode, 1)
        self.assertIn("::error file=sqlite/2_extra.down.sql,line=3::", p.stdout)
        self.assertIn("::sandbox-summary::", p.stdout)
        self.assertNotIn("SYNTHETIC_PRIVATE_SENTINEL", p.stdout)

    def test_no_relevant_files_is_quiet(self):
        p = self.run_cli("--ci")
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))

    def test_other_dialect_ignored(self):
        self.folder = self.root / "postgres"
        self.folder.mkdir()
        self.write("001_users.up.sql", "CREATE EXTENSION citext;")
        self.assertEqual(rw.check(self.root), [])

    def test_dialect_marker_anywhere(self):
        self.folder = self.root / "db"
        self.folder.mkdir()
        self.fixture()
        self.assertFalse(rw.check(self.root))
        self.assertEqual(len(rw.check(self.root, force=True)), 2)
        self.write("1_initial.up.sql", "-- dialect: sqlite\nCREATE TABLE products(id INT, tag TEXT);")
        self.assertEqual(len(rw.check(self.root)), 2)

    def test_malformed_and_unclosed_transactions(self):
        for down in ["NOT_SQL;", "BEGIN; SELECT 1;", "PRAGMA foreign_keys=OFF;",
                     "ATTACH DATABASE ':memory:' AS other;", "SELECT load_extension('missing');"]:
            with self.subTest(down=down):
                self.fixture(down=down)
                self.assertEqual(self.result()["status"], "error")

    def test_incomplete_baseline_prevents_pass(self):
        self.fixture(seed="SELECT 1;")
        self.assertEqual(self.result()["status"], "error")

    def test_unsupported_constraints_need_fixture(self):
        self.fixture()
        self.write("1_initial.up.sql", "CREATE TABLE products(tag TEXT CHECK(tag IN ('A','B')));")
        self.assertEqual(self.result()["status"], "error")
        self.write("2_extra.witness.sql", "INSERT INTO products VALUES('A');")
        self.assertEqual(self.result()["status"], "pass")

    def test_invalid_base_never_silently_passes(self):
        self.assertEqual(self.run_cli("--base", "unavailable").returncode, 2)
        self.assertEqual(self.run_cli("--base", "1111111").returncode, 2)

    def test_no_unpaired_or_duplicate_versions(self):
        self.fixture()
        self.write("02_again.up.sql", "SELECT 1;")
        self.assertRaises(rw.Problem, rw.check, self.root)
        (self.folder / "02_again.up.sql").unlink()
        (self.folder / "2_extra.down.sql").unlink()
        self.assertRaises(rw.Problem, rw.check, self.root)

    def test_missing_down_is_an_error_in_json(self):
        self.write("1_x.up.sql", "CREATE TABLE x(id INT);")
        p = self.run_cli("--json")
        self.assertEqual(p.returncode, 2)
        self.assertIn("matching", json.loads(p.stdout)["error"])

    def test_second_clean_git_repository(self):
        def git(*args):
            return subprocess.check_output(["git", "-c", "user.name=Local Test",
                "-c", "user.email=test@example.invalid", *args], cwd=self.root,
                stderr=subprocess.STDOUT, text=True).strip()

        self.fixture()
        dest = self.root / "checks"
        shutil.copytree(CLI.parent, dest)
        cli = dest / "witness.py"
        git("init", "-q", "-b", "main")
        git("add", ".")
        git("commit", "-qm", "Install copied check")
        base = git("rev-parse", "HEAD")
        self.write("notes.md", "Unrelated edits")
        git("add", ".")
        git("commit", "-qm", "Notes")
        p = self.run_cli("--ci", base=base, cli=cli)
        self.assertEqual((p.returncode, p.stdout), (0, ""))
        self.write("2_extra.down.sql", "DELETE FROM products;\nALTER TABLE products DROP COLUMN extra;")
        git("commit", "-qam", "Lose rows")
        p = self.run_cli("--json", base=base, cli=cli)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(json.loads(p.stdout)["checked"], 1)
        self.write("2_extra.down.sql", "ALTER TABLE products DROP COLUMN extra;\n-- fixed")
        git("commit", "-qam", "Restore rows")
        p = self.run_cli("--ci", base=base, cli=cli)
        self.assertEqual(p.returncode, 0)
        self.assertIn("PASS", p.stdout)


if __name__ == "__main__":
    unittest.main()
