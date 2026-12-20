#!/usr/bin/env python3
"""Check rows.txt and row_table.tsv against the pinned tables. Usage: MODEM_SRC=DIR python3 -I test_rows.py
MODEM_SRC holds the pinned tree's conformance/ directory (README "Check the row list")."""
import json, os, sys, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = os.environ.get("MODEM_SRC")
sys.path.insert(0, str(HERE))


class RowList(unittest.TestCase):
    def test_rows_are_the_runnable_rows_of_the_tables(self):
        import gen_rows
        self.assertTrue(SRC, "set MODEM_SRC")
        keys = set()
        for ed in gen_rows.EDITIONS:
            keys |= {r["id"] for r in json.loads((Path(SRC) / "conformance/tables" / f"{ed}.json").read_text())["rows"]}
        self.assertEqual(len(keys), 116)
        _, ids = gen_rows.runnable_ids(SRC)
        rows = (HERE / "rows.txt").read_text().split("\n")[:-1]
        self.assertEqual(rows, ids)
        self.assertEqual((len(rows), len(set(rows))), (91, 91))
        self.assertEqual((HERE / "row_table.tsv").read_text(), "".join(gen_rows.table_lines(SRC, ids)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
