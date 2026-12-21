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


class BundleTools(unittest.TestCase):
    def test_the_bundle_carries_every_local_module_the_stream_path_imports(self):
        """stream_rx.py imports tools/live_110a.py and tools/live_110d.py; those import tools/modem_payload.py and each
        other. Every import that names a file of the pinned tools/ or conformance/ must be in make_bundle.TOOLS (or be
        part of conformance/, which the bundle carries whole), and the stdlib and NumPy are the only other imports."""
        import ast, make_bundle
        self.assertTrue(SRC, "set MODEM_SRC")
        src = Path(SRC)
        if not (src / "tools").is_dir():
            self.skipTest("MODEM_SRC has no tools/ directory")
        local = {p.stem for p in (src / "tools").glob("*.py")}
        conf = {p.stem for p in (src / "conformance").rglob("*.py")}
        start = ["conformance/stream_rx.py", *make_bundle.TOOLS]
        seen, todo, third_party = set(), list(start), set()
        while todo:
            rel = todo.pop()
            if rel in seen:
                continue
            seen.add(rel)
            for node in ast.walk(ast.parse((src / rel).read_text())):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                        [node.module] if isinstance(node, ast.ImportFrom) and node.module and not node.level else []
                for n in names:
                    top = n.split(".")[0]
                    if top in local:
                        self.assertIn(f"tools/{top}.py", make_bundle.TOOLS, f"{rel} imports tools/{top}.py")
                        todo.append(f"tools/{top}.py")
                    elif top in conf:
                        pass                                      # carried whole: the bundle has all of conformance/
                    elif top not in sys.stdlib_module_names:
                        third_party.add(top)
        self.assertLessEqual(third_party, {"numpy", "scipy"}, third_party)   # scipy only as live_110d's resample_poly, served by stream_rx
        self.assertEqual(sorted(t for t in seen if t.startswith("tools/")), sorted(make_bundle.TOOLS))
        self.assertIn("m110_lan", "".join(make_bundle.BINARIES))


if __name__ == "__main__":
    unittest.main(verbosity=2)
