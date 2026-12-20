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
        # the admission floor sits above the task limit and the address-space allowance fits a 750 MiB board
        self.assertGreater(s["resources"]["min_available_mib"], s["resources"]["peak_ram_mib"])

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
        self.assertIn("--no-git-metadata", v["argv"])
        self.assertEqual(v["argv"][:3], ["/usr/bin/python3", "-I", "verify_task.py"])

    def test_commands_write_only_to_attempt_and_work_dirs(self):
        for c in self.spec["commands"].values():
            a = c["argv"]
            self.assertTrue(a[a.index("--out") + 1].startswith("{attempt_dir}/"))
            self.assertTrue(a[a.index("--work") + 1].startswith("{work_dir}/"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
