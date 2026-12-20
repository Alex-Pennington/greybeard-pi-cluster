#!/usr/bin/env python3
"""job.yaml against the cluster's general runner contract and against this workload's own files.
Usage: python3 -I test_job.py   (needs PyYAML; reads ../../../provision/general_job.py of this repository)"""
import re, sys, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROVISION = HERE.parents[2] / "provision"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(PROVISION))
import verify_task as V
import general_job as G


class Job(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = (HERE / "job.yaml").read_bytes()
        cls.spec = G.load(cls.raw)
        cls.rows = (HERE / "rows.txt").read_text().split()
        cls.table = V.load_table()

    def test_passes_the_runner_contract_with_274_tasks(self):
        s = self.spec
        self.assertEqual(len(s["tasks"]), 274)
        groups = [t["group"] for t in s["tasks"]]
        self.assertEqual({g: groups.count(g) for g in set(groups)}, {"smoke": 1, "zero": 91, "knownbad": 91, "short": 91})
        self.assertEqual(s["smoke"]["task"], f"smoke/{V.SMOKE_ROW}/d1c1")

    def test_tasks_are_the_rows_at_seeds_1_1(self):
        for group in ("zero", "knownbad", "short"):
            self.assertEqual([t["params"]["row"] for t in self.spec["tasks"] if t["group"] == group], self.rows)
        for t in self.spec["tasks"]:
            self.assertEqual((t["seed"], t["params"]["chan_seed"]), (1, 1))
            self.assertEqual(t["id"], f"{t['group']}/{t['params']['row']}/d1c1")
            self.assertIn(t["params"]["row"], self.table)
            if t["group"] == "short":
                self.assertEqual(t["params"]["seconds"], V.short_seconds(t["params"]["row"]))

    def test_one_memory_figure(self):
        s = self.spec
        self.assertEqual(s["resources"]["peak_ram_mib"], V.MAX_RSS_MB)
        for g, c in s["commands"].items():
            a = c["argv"]
            self.assertEqual(a[a.index("--max-rss-mb") + 1], str(V.MAX_RSS_MB), g)
        v = s["verifier"]["argv"]
        self.assertEqual(v[v.index("--max-rss-mb") + 1], str(V.MAX_RSS_MB))
        # the admission floor covers the RAM the attempt holds in /dev/shm (bundle ZIP, unpacked bundle, scratch)
        # plus the task limit plus the worker's own 128 MiB stop, and a surveyed board (734 MiB) clears it
        r = s["resources"]
        self.assertGreaterEqual(r["min_available_mib"], 13 + 41 + 17 + r["peak_ram_mib"] + 128)
        self.assertLessEqual(r["min_available_mib"], 734)
        self.assertLessEqual(r["peak_ram_mib"], 640)

    def test_every_task_names_the_pinned_commit_and_skips_git(self):
        for g, c in self.spec["commands"].items():
            a = c["argv"]
            self.assertEqual(a[a.index("--modem-commit") + 1], V.PINNED_COMMIT, g)
            self.assertIn("--no-git-metadata", a)

    def test_bundle_carries_numpy_not_scipy(self):
        deps = " ".join(self.spec["target"]["dependencies"])
        self.assertIn("NumPy 2.1.3 is bundled", deps)
        self.assertNotIn("python3-scipy (", deps)

    def test_pin_is_the_checkers_pin(self):
        self.assertEqual(self.spec["source"]["git_commit"], V.PINNED_COMMIT)
        self.assertEqual(sorted(self.spec["build"]["binaries"]), sorted(
            "build/" + b for b in ("bM/bin/modem_tx_wav", "bM/bin/m110a_rx", "bM/bin/m110d_tx", "bM/bin/m110d_rx",
                                   "dsp/appc_tx", "dsp/appc_rx", "conformance/m110d_chan")))

    def test_exit_codes_and_verifier(self):
        c = self.spec["commands"]
        self.assertEqual((c["smoke"]["exit_codes"], c["zero"]["exit_codes"]), ([0], [0]))
        self.assertIn(1, c["short"]["exit_codes"])
        self.assertEqual(self.spec["smoke"]["expect_exit"], 0)
        v = self.spec["verifier"]
        self.assertEqual(v["accept_exit"], [0])
        self.assertNotIn("--no-git-metadata", v["argv"])      # the verifier requires the exact commit in the record
        self.assertEqual(v["argv"][:3], ["/usr/bin/python3", "-I", "verify_task.py"])

    def test_commands_write_only_to_attempt_and_work_dirs(self):
        for c in self.spec["commands"].values():
            a = c["argv"]
            self.assertTrue(a[a.index("--out") + 1].startswith("{attempt_dir}/"))
            self.assertTrue(a[a.index("--work") + 1].startswith("{work_dir}/"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
