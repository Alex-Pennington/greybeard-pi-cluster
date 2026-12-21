#!/usr/bin/env python3
"""full_task.py with a stand-in conformance/run_line.py: the command line each of the two paths hands the runner.
Usage: python3 -I test_full_task.py   (standard library only; writes under a fresh temporary directory)"""
import json, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import limits as L

ROW = "110D-C-9600VL-poor"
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

    def test_file_and_stream_tasks_get_their_own_path_and_limit(self):
        lim = L.read_limits()
        commit = (HERE / "modem_commit.txt").read_text().strip()
        for task, path in ((ROW, "file"), (ROW + "__stream", "stream")):
            p, args, root = self.run_task(f"conformance/{task}/d1c1")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(args[0], ROW)                                   # the row, never the task name
            self.assertEqual(args[args.index("--rx-path") + 1], path)
            self.assertEqual(args[args.index("--max-rss-mb") + 1], lim[task]["peak_ram_mib"])
            self.assertEqual(args[args.index("--modem-commit") + 1], commit)
            self.assertIn("--no-git-metadata", args)
            for flag in ("--seconds", "--bits", "--sim", "--precheck", "--stream-pace"):
                self.assertNotIn(flag, args)                                 # the row's full duration, the pinned simulator
            self.assertEqual(args[args.index("--data-seed") + 1:args.index("--data-seed") + 2], ["1"])
            self.assertEqual(args[args.index("--chan-seed") + 1], "1")
            self.assertEqual((root / "attempt" / "exit").read_text(), "0\n")
        self.assertNotEqual(lim[ROW]["peak_ram_mib"] + lim[ROW]["timeout_seconds"],
                            lim[ROW + "__stream"]["peak_ram_mib"] + lim[ROW + "__stream"]["timeout_seconds"])

    def test_refuses_what_it_cannot_map(self):
        for task, seed in ((f"conformance/{ROW}/d1c1", "2"), (f"conformance/{ROW}__stream/d2c1", "1"),
                           (f"short/{ROW}/d1c1", "1"), (f"conformance/{ROW}__file/d1c1", "1")):
            p, args, _ = self.run_task(task, seed)
            self.assertIsNone(args, task)
            self.assertNotEqual(p.returncode, 0, task)

    def test_every_task_of_the_job_resolves(self):
        lim = L.read_limits()
        for task, l in lim.items():
            self.assertEqual(task, l["row"] + ("__stream" if l["rx_path"] == "stream" else ""))
        self.assertEqual(len(lim), 182)


if __name__ == "__main__":
    unittest.main(verbosity=2)
