"""Offline tests. Build tests require the pinned source and compiler."""
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gen_job
import run
import make_bundle
import verify

BUILD = HERE / ".build"
JOB = yaml.safe_load((HERE / "job.yaml").read_bytes())
PEAK = HERE.with_name("mercury-rung-peak") / "job.yaml"


class Submission(unittest.TestCase):
    def test_generation(self):
        pins = dict(sha256=JOB["bundle"]["sha256"], binaries=JOB["build"]["binaries"])
        self.assertEqual(gen_job.render(pins, False), (HERE / "job.yaml").read_text())
        self.assertEqual(gen_job.render(pins, True), PEAK.read_text())
        peak = yaml.safe_load(PEAK.read_bytes())
        self.assertEqual(peak["resources"]["peak_ram_mib"], 480)
        self.assertEqual(peak["resources"]["min_available_mib"], 690)
        self.assertEqual(peak["resources"]["timeout_seconds"], 3600)
        self.assertEqual(peak["commands"], JOB["commands"])
        self.assertEqual([t["id"] for t in peak["tasks"]],
                         [verify.SMOKE, "datac1.ccir-flutter.s01", "datac17.ccir-flutter.s01"])
        for task in peak["tasks"]:
            self.assertIn(task, JOB["tasks"])

    def test_matrix(self):
        self.assertEqual(JOB["smoke"], dict(task=verify.SMOKE, boards=1, expect_exit=0))
        self.assertEqual(len(JOB["tasks"]), 251)
        self.assertEqual(JOB["tasks"][0], dict(id=verify.SMOKE, seed=1, group="smoke",
                                               params=dict(mode="datac1", channel="awgn")))
        ids = set()
        for task in JOB["tasks"][1:]:
            p = task["params"]
            self.assertEqual(task["id"], f"{p['mode']}.{p['channel']}.s{task['seed']:02d}")
            self.assertEqual(task["group"], "sweep")
            ids.add(task["id"])
        self.assertEqual(ids, {f"{m}.{c}.s{s:02d}"
                               for m in ("datac1", "datac3", "datac17", "qam16c2", "qam64c2")
                               for c in ("awgn", "ccir-good", "ccir-moderate", "ccir-poor", "ccir-flutter")
                               for s in range(1, 11)})

    def test_worker_arguments(self):
        cases = [
            (JOB["tasks"][0], [["datac1", "20", "-10", "20", "1", "awgn", "1"],
                               ["datac1", "20", "-20", "-20", "1", "awgn", "1"]]),
            (next(t for t in JOB["tasks"] if t["id"] == "datac3.ccir-poor.s07"),
             [["datac3", "100", "-5", "20", "1", "ccir-poor", "7"]]),
        ]
        for task, expected in cases:
            with tempfile.TemporaryDirectory(dir=HERE) as tmp, patch("run.subprocess.run") as call:
                argv = JOB["commands"][task["group"]]["argv"]
                self.assertEqual(argv[:3], ["/usr/bin/python3", "-I", "run.py"])
                values = {"{attempt_dir}": tmp, "{seed}": str(task["seed"]), "{group}": task["group"],
                          "{param.mode}": task["params"]["mode"], "{param.channel}": task["params"]["channel"]}
                run.main(*(values[word] for word in argv[3:]))
                self.assertEqual([c.args[0] for c in call.call_args_list],
                                 [[HERE / "rung_sweep", *args] for args in expected])
                for c in call.call_args_list:
                    self.assertTrue(c.kwargs["check"])
                    self.assertEqual(Path(c.kwargs["stdout"].name).read_text(), f"seed {task['seed']}\n")

    def test_rebuild(self):
        with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
            a, b = Path(tmp) / "a.zip", Path(tmp) / "b.zip"
            pins = make_bundle.bundle(a)
            self.assertEqual(pins, make_bundle.bundle(b))
            self.assertEqual(a.read_bytes(), b.read_bytes())
            self.assertEqual(pins["sha256"], JOB["bundle"]["sha256"])
            with zipfile.ZipFile(a) as z:
                self.assertEqual(hashlib.sha256(z.read("rung_sweep")).hexdigest(),
                                 JOB["build"]["binaries"]["rung_sweep"])
                self.assertLess(pins["size"] + pins["unpacked"], 8 << 20)


class Verification(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        (self.path / "exit").write_bytes(b"0\n")
        (self.path / "runner.log").touch()
        for name in ("reference.txt", "negative.txt"):
            (self.path / name).write_bytes(b"seed 1\n" + (HERE / name).read_bytes())
        self.ref = (self.path / "reference.txt").read_text()

    def smoke(self, status="0"):
        result = subprocess.run(["/usr/bin/python3", "-I", "-B", HERE / "verify.py", self.path,
                                 verify.SMOKE, "1", status], capture_output=True)
        self.assertEqual(result.stdout + result.stderr, b"")
        return result.returncode

    def test_real_controls(self):
        self.assertEqual(self.smoke(), 0)

    def test_negative_delivery(self):
        path = self.path / "negative.txt"
        path.write_text(path.read_text().replace("0/20", "1/20").replace(" - ", " +1.0 "))
        self.assertEqual(self.smoke(), 1)

    def test_reference_drift(self):
        (self.path / "reference.txt").write_text(self.ref.replace("-14.2", "-14.1"))
        self.assertEqual(self.smoke(), 1)

    def test_exit(self):
        self.assertEqual(self.smoke("1"), 1)
        (self.path / "exit").write_text("1\n")
        self.assertEqual(self.smoke(), 1)

    def test_missing_or_extra(self):
        extra = self.path / "second.txt"
        extra.touch()
        self.assertEqual(self.smoke(), 1)
        extra.unlink()
        (self.path / "negative.txt").unlink()
        self.assertEqual(self.smoke(), 1)

    def check_rows(self, text):
        return verify.valid(text.encode(), "datac1", "awgn", 1, 20, -10, 20)

    def test_points(self):
        lines = self.ref.splitlines(keepends=True)
        for replacement in ([], [lines[3], lines[3]], [lines[4], lines[3]], [lines[3], lines[5]]):
            with self.subTest(replacement=replacement):
                self.assertFalse(self.check_rows("".join(lines[:3] + replacement + lines[5:])))

    def test_fields(self):
        for old, new in [("-14.2", "nan"), ("+1.6", "bad"), ("+1.6", "-"),
                         ("11/20", "x/20"), ("510\n", "bad\n"), ("11/20", "21/20"),
                         ("11/20       20/20", "11/20       10/20"),
                         ("11/20       20/20", "11/20       21/20"),
                         ("11/20", "11/21"), ("20 trials", "19 trials"),
                         ("datac1", "datac3"), ("awgn", "ccir-good"), ("seed 1", "seed 2")]:
            with self.subTest(old=old, new=new):
                self.assertIn(old, self.ref)
                self.assertFalse(self.check_rows(self.ref.replace(old, new)))

    def test_task_identity(self):
        lines = self.ref.splitlines(keepends=True)
        data = "".join(lines[:3] + lines[8:]).replace("/20", "/100").replace("20 trials", "100 trials")
        for name in ("reference.txt", "negative.txt"):
            (self.path / name).unlink()
        (self.path / "sweep.txt").write_text(data)
        self.assertTrue(verify.verify(self.path, "datac1.awgn.s01", 1, "0"))
        for task, seed in [("datac3.awgn.s01", 1), ("datac1.ccir-good.s01", 1),
                           ("datac1.awgn.s02", 1), ("datac1.awgn.s02", 2)]:
            self.assertFalse(verify.verify(self.path, task, seed, "0"))


if __name__ == "__main__":
    unittest.main()
