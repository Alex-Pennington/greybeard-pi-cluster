#!/usr/bin/env python3
"""timing_task.py against stand-in programs: which child is measured, its CPU, its memory. No modem needed.

    python3 -I -B test_timing_task.py        (run it with Python 3.12 and 3.13, the two the workers have)
"""
import os, subprocess, sys, tempfile, time, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import timing_task as T

BURN = "import time\nx=bytearray(%d<<20)\nt=time.process_time()\nwhile time.process_time()-t<%g: pass\n"


class Measure(unittest.TestCase):
    def setUp(self):
        self.saved = os.waitpid, subprocess.Popen
        os.waitpid, subprocess.Popen = T._waitpid, T.Popen
        T.RUNS.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.tool = Path(self.tmp.name) / "m110d_rx"
        self.tool.symlink_to(sys.executable)

    def tearDown(self):
        os.waitpid, subprocess.Popen = self.saved
        self.tmp.cleanup()

    def argv(self, mib, cpu, flag="--stream"):
        return [str(self.tool), "-c", BURN % (mib, cpu), flag]

    def test_only_the_live_receiver_is_measured(self):
        subprocess.run([sys.executable, "-c", BURN % (300, 0.4)], check=True)       # a transmitter: not measured
        subprocess.run(self.argv(1, 0.0, "--file"), check=True)                     # the receiver's file mode: not either
        subprocess.run(self.argv(150, 0.3), check=True)
        (run,) = map(T.finished, T.RUNS)
        self.assertEqual((run["tool"], run["exit"]), ("m110d_rx", 0))
        self.assertTrue(0.3 <= run["cpu_s"] < 0.6, run)
        self.assertTrue(150 <= run["peak_mib"] < 190, run)

    def test_poll_and_kill(self):
        p = subprocess.Popen(self.argv(100, 30))
        time.sleep(0.6)
        self.assertIsNone(p.poll())
        p.terminate()
        while p.poll() is None:
            time.sleep(0.01)
        (run,) = map(T.finished, T.RUNS)
        self.assertEqual(run["exit"], -15)
        self.assertTrue(0 < run["cpu_s"] <= run["wall_s"] + 0.1, run)

    def test_a_large_parent_does_not_count(self):
        block = bytearray(400 << 20)
        subprocess.run(self.argv(60, 0.5), check=True)
        (run,) = map(T.finished, T.RUNS)
        self.assertEqual(run["peak_source"], "vmhwm")
        self.assertTrue(60 <= run["peak_mib"] < 100 and run["floor_mib"] >= 400, run)
        del block

    def test_without_proc_a_large_parent_is_an_upper_bound(self):
        usage = subprocess.run(self.argv(5, 0.2), check=True) and T.RUNS[0]
        usage["vmhwm_kib"], usage["floor_kib"] = None, 1 << 30
        self.assertEqual(T.finished(usage)["peak_source"], "upper-bound")


if __name__ == "__main__":
    unittest.main()
