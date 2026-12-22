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
        cls.table = {r: dict(family=f, duration=d, rate=rate) for r, f, d, rate in L.read_table()}
        cls.plan = {}
        for l in cls.lim.values():
            cls.plan.setdefault((l["row"], l["rx_path"]), []).append(l)

    def test_limits_file_is_what_limits_py_writes(self):
        self.assertEqual((HERE / "limits.tsv").read_text(), L.render())

    def test_every_row_and_path_is_covered_for_its_whole_required_time(self):
        self.assertEqual(sorted(self.plan), sorted((r, p) for r in self.rows for p in ("file", "stream")))
        for (row, path), parts in self.plan.items():
            t, n = self.table[row], int(parts[0]["segments"])
            secs = {int(p["segment_s"]) for p in parts}
            self.assertEqual(len(secs), 1, row)
            secs = secs.pop()
            if n == 0:                                   # whole: rows of 600 s or less
                self.assertLessEqual(t["duration"], 600)
                self.assertEqual([(p["segment"], p["seed"], p["segment_s"]) for p in parts], [("0", "1", str(t["duration"]))])
                continue
            self.assertGreater(t["duration"], 600)
            self.assertEqual([int(p["segment"]) for p in parts], list(range(1, n + 1)), row)
            self.assertGreaterEqual(n * secs, t["duration"], row)
            self.assertLess((n - 1) * secs, t["duration"], row)
            self.assertEqual((t["rate"] * secs) % 8, 0, row)                             # whole bytes per segment
            self.assertGreaterEqual(n * (t["rate"] * secs // 8 * 8), t["rate"] * t["duration"], row)

    def test_segment_counts(self):
        count = {(t["family"], t["duration"]): int(self.plan[row, "file"][0]["segments"]) for row, t in self.table.items()}
        self.assertEqual(count, {("serial", 3600): 9, ("appc", 3600): 3, ("appd", 3600): 3, ("appc", 18000): 15,
                                 ("appd", 18000): 15, ("appc", 300): 0, ("appd", 300): 0, ("appd", 600): 0})

    def test_doppler_sweep_segments_hold_whole_sweep_periods(self):
        sweeps = [(row, parts) for (row, _), parts in self.plan.items() if row.endswith("-doppler-sweep")]
        self.assertEqual(len(sweeps), 6)
        for row, parts in sweeps:
            for p in parts:
                periods = int(p["segment_s"]) * 3.5 / 300                 # D.6.5: a period of 300/3.5 s
                self.assertEqual(periods, round(periods), row)

    def test_segment_seeds_are_100_plus_k_unique_and_never_the_full_length_seed(self):
        for (row, path), parts in self.plan.items():
            seeds = [int(p["seed"]) for p in parts]
            self.assertEqual(len(set(seeds)), len(seeds), row)
            if int(parts[0]["segments"]):
                self.assertEqual(seeds, [100 + int(p["segment"]) for p in parts], row)
                self.assertNotIn(1, seeds)                                # seed 1: the earlier full-length runs
            # both paths run the same data and channel seeds
            self.assertEqual(seeds, [int(p["seed"]) for p in self.plan[row, "file"]])

    def test_job_is_the_plan_once_each(self):
        s = self.spec
        self.assertEqual(sorted(t["id"] for t in s["tasks"]), sorted("conformance/" + k for k in self.lim))
        self.assertEqual((len(self.rows), len(s["tasks"]), len({t["id"] for t in s["tasks"]})), (91, 1434, 1434))
        for t in s["tasks"]:
            l = self.lim[t["id"][len("conformance/"):]]
            name = l["row"] + ("__stream" if l["rx_path"] == "stream" else "")
            seed = int(l["seed"])
            self.assertEqual((t["id"], t["seed"], t["group"]), (f"conformance/{name}/d{seed}c{seed}", seed, "conformance"))
            self.assertEqual(t["params"], dict(row=l["row"], rx_path=l["rx_path"]))

    def test_dispatch_order(self):
        """One canary segment of the heaviest row per family and path, then longest first."""
        got = [self.lim[t["id"][len("conformance/"):]] for t in self.spec["tasks"]]
        keys = {(l["family"], l["rx_path"]) for l in self.lim.values()}
        head = got[:len(keys)]
        self.assertEqual({(l["family"], l["rx_path"]) for l in head}, keys)
        for l in head:
            mine = [x for x in self.lim.values() if (x["family"], x["rx_path"]) == (l["family"], l["rx_path"]) and x["segment"] != "0"]
            self.assertEqual(l["segment"], "1")
            self.assertEqual((int(l["duration_s"]), int(l["est_wall_s"])),
                             max((int(x["duration_s"]), int(x["est_wall_s"])) for x in mine))
        walls = [int(l["est_wall_s"]) for l in got[len(keys):]]
        self.assertEqual(walls, sorted(walls, reverse=True))

    def test_task_resources_are_limits_tsv_and_the_envelope_covers_them(self):
        s = self.spec
        for t in s["tasks"]:
            l = self.lim[t["id"][len("conformance/"):]]
            self.assertEqual(t["resources"], dict(peak_ram_mib=int(l["peak_ram_mib"]), timeout_seconds=int(l["timeout_seconds"]),
                                                  scratch_mib=int(l["scratch_mib"])))
        for k in ("peak_ram_mib", "timeout_seconds", "scratch_mib"):
            self.assertEqual(s["resources"][k], max(t["resources"][k] for t in s["tasks"]))

    def test_limits_follow_the_measurements(self):
        ev = L.read_evidence()
        self.assertEqual(set(ev), {(l["class"], l["rx_path"]) for l in self.lim.values()})   # no unused, none missing
        for l in self.lim.values():
            e = ev[l["class"], l["rx_path"]]
            self.assertEqual(int(e["seconds"]), int(l["segment_s"]), l["task"])      # measured at the length that runs
            space, rss, wall = float(e["vmpeak_mib"]), float(e["rss_mib"]), float(e["wall_s"])
            self.assertGreaterEqual(int(l["peak_ram_mib"]), L.MEM_MARGIN * max(space, rss), l["task"])
            self.assertLess(int(l["peak_ram_mib"]), L.MEM_MARGIN * max(space, rss) + 64, l["task"])
            self.assertGreaterEqual(int(l["timeout_seconds"]), min(L.TIME_MARGIN * wall, L.CAP_S), l["task"])
            self.assertLessEqual(int(l["timeout_seconds"]), 3600, l["task"])
            self.assertLessEqual(2 * wall, 3600, l["task"])               # a host twice as slow still ends within the hour
            self.assertLessEqual(int(l["scratch_mib"]), 8192)             # general_job.X86_LIMITS

    def test_memory_target(self):
        """Every task asks 1,500 MiB or less but the classes whose measurement needs more."""
        over = {(l["class"], l["rx_path"]) for l in self.lim.values() if int(l["peak_ram_mib"]) > L.TARGET_MEM_MIB}
        ev = L.read_evidence()
        for key in over:
            self.assertGreater(L.MEM_MARGIN * max(float(ev[key]["vmpeak_mib"]), float(ev[key]["rss_mib"])),
                               L.TARGET_MEM_MIB - 64, key)

    def test_one_commit_one_command_x86(self):
        s = self.spec
        commit = (HERE / "modem_commit.txt").read_text().strip()
        self.assertRegex(commit, "^[0-9a-f]{40}$")
        self.assertEqual(s["source"]["git_commit"], commit)
        self.assertNotIn(commit, s["commands"]["conformance"]["argv"])      # the task carries no commit; the bundle does
        self.assertEqual(s["commands"]["conformance"]["argv"],
                         ["/usr/bin/python3", "-I", "full_task.py", "{task_id}", "{seed}", "{attempt_dir}", "{work_dir}"])
        self.assertEqual((s["build"]["architecture"], s["target"]["architecture"]), ("x86_64", "x86_64"))
        self.assertEqual(len(s["build"]["binaries"]), 8)
        self.assertIn("build/bM/bin/m110_lan", s["build"]["binaries"])
        self.assertEqual(s["smoke"]["task"], "conformance/110D-D-wid10L-doppler-shift-p75/d1c1")
        self.assertIn(s["smoke"]["task"], [t["id"] for t in s["tasks"]])

    def test_loopback_network_is_exactly_the_serial_stream_tasks(self):
        want = {"conformance/" + k for k, l in self.lim.items() if l["family"] == "serial" and l["rx_path"] == "stream"}
        got = {t["id"] for t in self.spec["tasks"] if "network" in t}
        self.assertEqual(len(want), 33 * 9)
        self.assertEqual(got, want)
        for t in self.spec["tasks"]:
            if "network" in t:
                self.assertEqual(t["network"], "loopback")

    def test_runner_contract_when_the_loader_knows_x86(self):
        import general_job as G
        if not hasattr(G, "X86"):
            self.skipTest("this checkout's general_job.py is ARM64-only")
        try:
            G.load(self.raw)
        except ValueError:
            # the loader may not know the per-task `network` key yet: the manifest minus that key must still load
            spec = yaml.safe_load(self.raw)
            for t in spec["tasks"]:
                t.pop("network", None)
            G.load(yaml.safe_dump(spec, sort_keys=False, width=100).encode())
            self.skipTest("general_job.py does not accept the per-task network key yet (greybeard-pi-cluster#23)")


if __name__ == "__main__":
    unittest.main(verbosity=2)
