#!/usr/bin/env python3
"""job.yaml against this workload's own files, and (when the repository's loader knows x86) the runner contract.
Usage: python3 -I test_job.py   (needs PyYAML)"""
import sys, unittest
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[2] / "provision"))
import limits as L


class Job(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = (HERE / "job.yaml").read_bytes()
        cls.spec = yaml.safe_load(cls.raw)
        cls.rows = (HERE / "rows.txt").read_text().split()
        cls.lim = L.read_limits()
        cls.pad = {r for r, l in cls.lim.items() if int(l["timeout_seconds"]) == L.APPC_FADING_MIN_S}

    def test_limits_file_is_what_limits_py_writes(self):
        self.assertEqual((HERE / "limits.tsv").read_text(), L.render())

    def test_91_tasks_one_per_row_seed_1(self):
        s = self.spec
        self.assertEqual([t["params"]["row"] for t in s["tasks"]], self.rows)
        self.assertEqual(len(self.rows), 91)
        for t in s["tasks"]:
            self.assertEqual((t["seed"], t["group"], t["id"]), (1, "conformance", f"conformance/{t['params']['row']}/d1c1"))

    def test_task_resources_are_limits_tsv_and_the_envelope_covers_them(self):
        s = self.spec
        for t in s["tasks"]:
            l = self.lim[t["params"]["row"]]
            self.assertEqual(t["resources"], dict(peak_ram_mib=int(l["peak_ram_mib"]), timeout_seconds=int(l["timeout_seconds"]),
                                                  scratch_mib=int(l["scratch_mib"])))
        for k in ("peak_ram_mib", "timeout_seconds", "scratch_mib"):
            self.assertEqual(s["resources"][k], max(t["resources"][k] for t in s["tasks"]))

    def test_margins_and_caps(self):
        for r, l in self.lim.items():
            mem, wall = int(l["est_peak_mib"]), int(l["est_wall_s"])
            self.assertLessEqual(int(l["peak_ram_mib"]), L.CAP_MEM_MIB)
            self.assertLessEqual(int(l["timeout_seconds"]), L.CAP_S)
            if "tight-mem" not in l["flags"]:
                self.assertGreaterEqual(int(l["peak_ram_mib"]), mem * L.MEM_MARGIN)
            if "tight-time" not in l["flags"] and l["row"] not in self.pad:
                self.assertGreaterEqual(int(l["timeout_seconds"]), wall * L.TIME_MARGIN)

    def test_appc_poor_18000_s_timeout_is_36000(self):
        poor = [r for r, l in self.lim.items() if l["family"] == "appc" and l["duration_s"] == "18000"]
        self.assertEqual(len(poor), 10)
        for r in poor:
            self.assertEqual(int(self.lim[r]["timeout_seconds"]), 36000)
        for r, l in self.lim.items():
            if l["family"] == "appd":
                self.assertLessEqual(int(l["timeout_seconds"]), 7260)

    def test_one_commit_one_command_x86(self):
        s = self.spec
        commit = (HERE / "modem_commit.txt").read_text().strip()
        self.assertRegex(commit, "^[0-9a-f]{40}$")
        self.assertEqual(s["source"]["git_commit"], commit)
        self.assertNotIn(commit, s["commands"]["conformance"]["argv"])      # the task carries no commit; the bundle does
        self.assertEqual(s["commands"]["conformance"]["argv"],
                         ["/usr/bin/python3", "-I", "full_task.py", "{task_id}", "{seed}", "{attempt_dir}", "{work_dir}"])
        self.assertEqual((s["build"]["architecture"], s["target"]["architecture"]), ("x86_64", "x86_64"))
        self.assertEqual(len(s["build"]["binaries"]), 7)
        self.assertIn(s["smoke"]["task"], [t["id"] for t in s["tasks"]])

    def test_runner_contract_when_the_loader_knows_x86(self):
        import general_job as G
        if not hasattr(G, "X86"):
            self.skipTest("this checkout's general_job.py is ARM64-only")
        G.LIMITS.update(peak_ram_mib=(16, 13312), scratch_mib=(1, 1088), timeout_seconds=(1, 43200))
        G.X86_PEAK_RAM_MIB, G.X86_TIMEOUT_SECONDS = 13312, 43200
        G.load(self.raw)


if __name__ == "__main__":
    unittest.main(verbosity=2)
