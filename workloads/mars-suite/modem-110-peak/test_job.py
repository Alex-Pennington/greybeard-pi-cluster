#!/usr/bin/env python3
"""job.yaml of the peak-memory measurement against the cluster's general runner contract and against the
modem-110-short files it reuses.
Usage: python3 -I test_job.py   (needs PyYAML; reads ../../../provision/general_job.py of this repository)"""
import sys, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHORT = HERE.parent / "modem-110-short"
PROVISION = HERE.parents[2] / "provision"
for p in (SHORT, PROVISION):
    sys.path.insert(0, str(p))
import verify_task as V
import general_job as G
import gen_job as S      # modem-110-short's: its directory is first on sys.path


class Peak(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = (HERE / "job.yaml").read_bytes()
        cls.spec = G.load(cls.raw)
        cls.short = G.load((SHORT / "job.yaml").read_bytes())
        cls.rows = (SHORT / "rows.txt").read_text().split()

    def test_five_tasks_and_a_smoke_that_is_one_of_them(self):
        ids = [t["id"] for t in self.spec["tasks"]]
        self.assertEqual(ids, ["short/110A-2400L-1fixed/d1c1", "short/110A-2400L-2f-2ms-1hz/d1c1",
                               "knownbad/110A-2400L-2f-2ms-5hz/d1c1", "knownbad/110B-2400L-2f-5ms-1hz/d1c1",
                               "selfcheck/selfcheck/d1c1"])      # selfcheck last: a FAIL must not stop the measurements
        self.assertEqual(self.spec["smoke"]["task"], "short/110A-2400L-2f-2ms-1hz/d1c1")
        for t in self.spec["tasks"][:-1]:
            self.assertIn(t["params"]["row"], self.rows)
            self.assertEqual((t["seed"], t["params"]["chan_seed"]), (1, 1))
            if t["group"] == "short":
                self.assertEqual(t["params"]["seconds"], 60)

    def test_same_pins_and_bundle_as_modem_110_short(self):
        for k in ("source", "bundle", "build", "target"):
            self.assertEqual(self.spec[k], self.short[k], k)
        self.assertEqual(self.spec["source"]["git_commit"], V.PINNED_COMMIT)

    def test_commands_are_the_shorts_with_the_peak_limit(self):
        for g in ("short", "knownbad"):
            a = self.spec["commands"][g]["argv"]
            b = self.short["commands"][g]["argv"]
            self.assertEqual(a[:a.index("--max-rss-mb")], b[:b.index("--max-rss-mb")])
            self.assertEqual(a[a.index("--max-rss-mb") + 1], "480")
            self.assertEqual(a[a.index("--max-rss-mb") + 2:], b[b.index("--max-rss-mb") + 2:])
            self.assertIn("--no-git-metadata", a)
            self.assertEqual(a[a.index("--modem-commit") + 1], V.PINNED_COMMIT)

    def test_selfcheck_task_runs_the_bundled_script_with_no_arguments(self):
        c = self.spec["commands"]["selfcheck"]
        self.assertEqual(c["argv"], ["/usr/bin/python3", "-I", "conformance/selfcheck.py"])
        self.assertEqual(c["exit_codes"], [0, 1])      # exit 1 returns the log; the verifier rejects it
        self.assertNotEqual(self.spec["smoke"]["task"], self.spec["tasks"][-1]["id"])   # smoke stays the heavy row

    def test_one_memory_figure_480_and_floor_from_the_budget(self):
        r, v = self.spec["resources"], self.spec["verifier"]["argv"]
        self.assertEqual(r["peak_ram_mib"], 480)
        # bundle ZIP 12.4 + unpacked 40.8 + scratch 8 (60 s rows) + task limit + the worker's 128 MiB stop
        self.assertGreaterEqual(r["min_available_mib"], 13 + 41 + 8 + r["peak_ram_mib"] + 128)
        self.assertLessEqual(r["min_available_mib"], 734)      # the lowest surveyed board
        self.assertEqual(v[v.index("--max-rss-mb") + 1], "480")
        self.assertEqual(v[:v.index("--max-rss-mb")], self.short["verifier"]["argv"][:self.short["verifier"]["argv"].index("--max-rss-mb")])
        self.assertNotIn("--no-git-metadata", v)

    def test_regenerates_byte_identically(self):
        import importlib.util, os, tempfile
        spec = importlib.util.spec_from_file_location("peak_gen_job", HERE / "gen_job.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        pins = dict(bundle=dict(sha256=self.spec["bundle"]["sha256"]), binaries=self.spec["build"]["binaries"])
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as d:
            out = Path(d) / "job.yaml"
            S.write(out, mod.spec(pins))
            self.assertEqual(out.read_bytes(), self.raw)


if __name__ == "__main__":
    unittest.main(verbosity=2)
