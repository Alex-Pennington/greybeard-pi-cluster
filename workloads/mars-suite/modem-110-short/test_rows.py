#!/usr/bin/env python3
"""Check rows.txt against the pinned tables. Usage: MODEM_SRC=DIR python3 -I test_rows.py
MODEM_SRC holds the pinned tree's conformance/ directory (README "Check the row list")."""
import json, os, re, sys, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = os.environ.get("MODEM_SRC")
SMOKE = "110B-C-3200VL-awgn"


class RowList(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not SRC:
            raise RuntimeError("set MODEM_SRC to the directory holding the pinned conformance/ tree")
        cls.raw = (HERE / "rows.txt").read_bytes().decode("utf-8")
        cls.rows = cls.raw.split("\n")
        assert cls.rows[-1] == "", "rows.txt must end with one newline"
        cls.rows = cls.rows[:-1]
        cls.keys = set()
        for ed in ("110A", "110B", "110D"):
            t = json.loads((Path(SRC) / "conformance" / "tables" / f"{ed}.json").read_text())
            cls.keys |= {r["id"] for r in t["rows"]}

    def test_table_has_116_keys(self):
        self.assertEqual(len(self.keys), 116)

    def test_exact_membership_in_table_keys(self):
        self.assertEqual([r for r in self.rows if r not in self.keys], [])

    def test_unique(self):
        self.assertEqual(len(self.rows), len(set(self.rows)))

    def test_no_control_characters(self):
        bad = [c for c in self.raw if (ord(c) < 32 and c != "\n") or ord(c) == 127 or ord(c) > 126]
        self.assertEqual(bad, [])
        for r in self.rows:
            self.assertRegex(r, r"^[0-9A-Za-z_-]+$")

    def test_counts(self):
        self.assertEqual(len(self.rows), 91)
        appcd = [r for r in self.rows if r.split("-")[1] in ("C", "D")]
        self.assertEqual(len(appcd), 58)
        self.assertEqual(len(self.rows) - len(appcd), 33)
        self.assertIn(SMOKE, self.rows)

    def test_row_table_matches_runner_resolution(self):
        sys.path.insert(0, str(HERE))
        import gen_rows
        _, ids = gen_rows.runnable_ids(SRC)
        self.assertEqual((HERE / "row_table.tsv").read_text(), "".join(gen_rows.table_lines(SRC, ids)))

    def test_matches_runner_plan(self):
        sys.path.insert(0, str(HERE))
        import gen_rows
        _, ids = gen_rows.runnable_ids(SRC)
        self.assertEqual(self.rows, ids)


if __name__ == "__main__":
    unittest.main(verbosity=2)
