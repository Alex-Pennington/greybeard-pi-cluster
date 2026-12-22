#!/usr/bin/env python3
"""full_task.py with a stand-in conformance/run_line.py: the command line each of the two paths hands the runner.
Usage: python3 -I test_full_task.py   (standard library only; writes under a fresh temporary directory)"""
import json, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import limits as L

ROW = "110D-C-9600VL-poor"                  # 18000 s: 15 segments of 1200 s
WHOLE = "110D-C-9600VL-doppler-shift-p75"   # 300 s: one task
FAKE = '''import json, pathlib, sys
def main(args):
    root = pathlib.Path(__file__).resolve().parent.parent
    (root / "args.json").write_text(json.dumps(args))
    return 0
'''


class FullTask(unittest.TestCase):
    def run_task(self, task_id, seed="1"):
        root = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
        for f in ("full_task.py", "limits.tsv", "modem_commit.txt"):
            shutil.copy(HERE / f, root / f)
        (root / "conformance").mkdir()
        (root / "conformance" / "run_line.py").write_text(FAKE)
        p = subprocess.run([sys.executable, "-I", str(root / "full_task.py"), task_id, seed, str(root / "attempt"), str(root / "work")],
                           capture_output=True, text=True)
        args = json.loads((root / "args.json").read_text()) if (root / "args.json").exists() else None
        return p, args, root

    def check_common(self, p, args, root, task, row, path, seed):
        lim = L.read_limits()[task]
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(args[0], row)                                   # the row, never the task name
        self.assertEqual(args[args.index("--rx-path") + 1], path)
        self.assertEqual(args[args.index("--max-rss-mb") + 1], lim["peak_ram_mib"])
        self.assertEqual(args[args.index("--modem-commit") + 1], (HERE / "modem_commit.txt").read_text().strip())
        self.assertIn("--no-git-metadata", args)
        for flag in ("--bits", "--sim", "--precheck", "--stream-pace"):
            self.assertNotIn(flag, args)                                 # the pinned simulator, nothing else overridden
        self.assertEqual(args[args.index("--data-seed") + 1], seed)
        self.assertEqual(args[args.index("--chan-seed") + 1], seed)
        self.assertEqual((root / "attempt" / "exit").read_text(), "0\n")

    def test_a_segment_passes_its_length_and_seed(self):
        for name, path in ((ROW, "file"), (ROW + "__stream", "stream")):
            p, args, root = self.run_task(f"conformance/{name}/d115c115", "115")
            self.check_common(p, args, root, f"{name}/d115c115", ROW, path, "115")
            self.assertEqual(args[args.index("--seconds") + 1], "1200")

    def test_a_whole_row_passes_no_length(self):
        for name, path in ((WHOLE, "file"), (WHOLE + "__stream", "stream")):
            p, args, root = self.run_task(f"conformance/{name}/d1c1")
            self.check_common(p, args, root, f"{name}/d1c1", WHOLE, path, "1")
            self.assertNotIn("--seconds", args)

    def test_an_unbroken_task_passes_no_length(self):
        row = "110D-D-wid0L-awgn"                                         # also three segments, seeds 101..103
        p, args, root = self.run_task(f"conformance/{row}/d1c1")
        self.check_common(p, args, root, f"{row}/d1c1", row, "file", "1")
        self.assertNotIn("--seconds", args)
        p, args, _ = self.run_task(f"conformance/{row}__stream/d1c1")    # the file path only
        self.assertIsNone(args)

    def test_refuses_what_it_cannot_map(self):
        for task, seed in ((f"conformance/{ROW}/d101c101", "102"), (f"conformance/{ROW}__stream/d102c101", "101"),
                           (f"short/{ROW}/d101c101", "101"), (f"conformance/{ROW}__file/d101c101", "101"),
                           (f"conformance/{ROW}/d1c1", "1"),                 # a segmented row has no seed 1 task
                           (f"conformance/{ROW}/d116c116", "116"),           # past the last segment
                           (f"conformance/{WHOLE}/d101c101", "101")):
            p, args, _ = self.run_task(task, seed)
            self.assertIsNone(args, task)
            self.assertNotEqual(p.returncode, 0, task)

    def test_every_task_of_the_job_resolves(self):
        lim = L.read_limits()
        for task, l in lim.items():
            self.assertEqual(task, l["row"] + ("__stream" if l["rx_path"] == "stream" else "") + f"/d{l['seed']}c{l['seed']}")
        self.assertEqual(len(lim), 1435)


if __name__ == "__main__":
    unittest.main(verbosity=2)
