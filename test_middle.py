"""Check interior sampling against independent SQLite executions."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from checks import witness as rw
import report


class MiddleKeys(unittest.TestCase):
    def test_stale_audit_passes_both_boundaries_but_loses_one_reservation(self):
        (bad, fixed), write = report.demo(middle=True)
        self.assertEqual([(r.get("probe", {}).get("edge"), r["status"]) for r in bad["runs"]],
                         [(None, "pass"), ("first", "pass"), ("last", "pass"), ("middle", "fail")])
        self.assertEqual((bad["line"], bad["rows"]["lots"]),
                         (2, dict(before=3, after=3, removed=1, added=1)))
        self.assertEqual(fixed["probes"]["tested"], 6)
        self.assertEqual([r["probe"]["edge"] for r in fixed["runs"][1:]],
                         ["first", "last", "middle"] * 2)
        for private in ("valve", "81429", "north", "south", "west"):
            self.assertNotIn(private, write)
            self.assertNotIn(private, report.render([bad, fixed], write))

        # Recreate each database from plain SQL, without the checker or its snapshots.
        for prefix, expected in ((report.STALE_LOT, 7), ("", 8)):
            with self.subTest(repaired=not prefix), closing(sqlite3.connect(":memory:")) as db:
                for name in ("001_lots.up.sql", "002_audit.witness.sql", "002_audit.up.sql"):
                    db.executescript((report.LOTS / name).read_text(encoding="utf8"))
                self.assertEqual(db.execute(write).rowcount, 1)
                query = "SELECT reserved FROM lots ORDER BY warehouse"
                self.assertEqual(db.execute(query).fetchall(), [(2,), (8,), (4,)])
                db.executescript(prefix + (report.LOTS / "002_audit.down.sql").read_text(encoding="utf8"))
                self.assertEqual(db.execute(query).fetchall(), [(2,), (expected,), (4,)])
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))

    def test_upper_middle_excludes_partial_keys_and_uses_binary_order(self):
        with closing(rw.database()) as db:
            db.executescript("""
                CREATE TABLE stock (sku TEXT COLLATE NOCASE, held INT, site INT,
                                    PRIMARY KEY(site, sku COLLATE BINARY));
                INSERT INTO stock VALUES ('z',5,0), ('',2,0), ('a',4,0), ('A',3,0),
                                         (NULL,7,0), ('b',9,NULL);
            """)
            plans = [p for p in rw.candidates(rw.snapshot(db), rw.schema(db)) if p.edge == "middle"]
            self.assertEqual([p.operation for p in plans], ["update", "delete"])
            self.assertEqual(db.execute(plans[0].command).rowcount, 1)
            self.assertEqual(db.execute("SELECT sku FROM stock WHERE held=5 ORDER BY sku").fetchall(),
                             [("a",), ("z",)])
            self.assertEqual(db.execute(plans[1].command).rowcount, 1)
            self.assertEqual(db.execute("SELECT count(*) FROM stock WHERE sku='a' COLLATE BINARY").fetchone(),
                             (0,))
            self.assertEqual(db.execute("SELECT count(*) FROM stock").fetchone(), (5,))

    def test_budget_reports_untried_middle_instead_of_claiming_coverage(self):
        with patch.object(rw, "MAX_PROBES", 2):
            item, = rw.check(report.LOTS, {"002_audit.down.sql"}, probe=True)
        self.assertEqual(item["probes"], dict(planned=6, attempted=2, tested=2,
                                             rejected=0, unchanged=0, stop="budget"))
        self.assertEqual([r["probe"]["edge"] for r in item["runs"][1:]], ["first", "last"])

    def test_cli_produces_a_matching_repaired_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "middle.html"
            subprocess.run([sys.executable, "-B", report.__file__, "--middle-demo", "--output", str(dest)],
                           check=True, capture_output=True, timeout=15)
            html = dest.read_text(encoding="utf8")
            data = json.loads(html.split('id="data">', 1)[1].split("</script>", 1)[0])
            bad, fixed = data["versions"]
            self.assertEqual(bad["probe"]["edge"], "middle")
            self.assertIn("OFFSET 1", data["demonstration"])
            self.assertEqual([r["status"] for r in fixed["runs"] if r.get("probe") == bad["probe"]],
                             ["pass"])


if __name__ == "__main__":
    unittest.main()
