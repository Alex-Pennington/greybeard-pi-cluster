#!/usr/bin/env python3
"""job.yaml against this workload's own files, and (when the repository's loader knows x86) the runner contract.
Usage: python3 -I test_job.py   (needs PyYAML)"""
import os, sys, tempfile, unittest
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[2] / "provision"))
import limits as L


FIRST_REPLACEMENT = HERE.parent / "modem-110-full-x86-2"
PIN_62 = HERE.parent / "modem-110-full-x86-3"
SMOKE = "conformance/110D-D-wid10L-doppler-shift-p75/d1c1"


class Job(unittest.TestCase):
    JOB, COUNT = HERE, 1436                  # the job directory and its number of tasks

    @classmethod
    def setUpClass(cls):
        cls.raw = (cls.JOB / "job.yaml").read_bytes()
        cls.spec = yaml.safe_load(cls.raw)
        cls.rows = (L.pin_dir(cls.JOB) / "rows.txt").read_text().split()
        cls.lim = L.read_limits(cls.JOB / "limits.tsv")
        cls.verified = L.read_verified(cls.JOB)
        cls.ids = ["conformance/" + k for k in cls.lim]                   # the tasks job.yaml lists, in plan order
        cls.ids = [i for i in cls.ids if i == SMOKE or i not in cls.verified]
        cls.table = {r: dict(family=f, duration=d, rate=rate) for r, f, d, rate in L.read_table(cls.JOB)}
        cls.plan, cls.unbroken = {}, {}
        for l in cls.lim.values():
            if "unbroken" in l["flags"].split(","):
                cls.unbroken[l["row"], l["rx_path"]] = l
            else:
                cls.plan.setdefault((l["row"], l["rx_path"]), []).append(l)

    def test_limits_file_is_what_limits_py_writes(self):
        self.assertEqual((self.JOB / "limits.tsv").read_text(), L.render(self.JOB))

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
        self.assertEqual((s["project"], s["job_name"]), ("mars-suite", self.JOB.name))
        self.assertEqual(sorted(t["id"] for t in s["tasks"]), sorted(self.ids))
        self.assertEqual((len(self.rows), len(s["tasks"]), len({t["id"] for t in s["tasks"]})), (91, self.COUNT, self.COUNT))
        for t in s["tasks"]:
            l = self.lim[t["id"][len("conformance/"):]]
            name = l["row"] + ("__stream" if l["rx_path"] == "stream" else "")
            seed = int(l["seed"])
            self.assertEqual((t["id"], t["seed"], t["group"]), (f"conformance/{name}/d{seed}c{seed}", seed, "conformance"))
            self.assertEqual(t["params"], dict(row=l["row"], rx_path=l["rx_path"]))

    def test_tasks_are_in_plan_order(self):
        """The order only breaks ties: the x86 lane sorts pending tasks by timeout."""
        self.assertEqual([t["id"] for t in self.spec["tasks"]], self.ids)

    def test_the_unbroken_run_is_the_whole_row_at_seed_1_beside_its_segments(self):
        self.assertEqual(list(self.unbroken), [("110D-D-wid0L-awgn", "file"), ("110B-C-3200VL-poor", "file")])
        for key, l in self.unbroken.items():
            self.assertEqual((l["task"], l["segment"], l["segments"], l["seed"]), (key[0] + "/d1c1", "0", "0", "1"))
            self.assertEqual((int(l["segment_s"]), int(l["duration_s"])), (self.table[key[0]]["duration"],) * 2)
            self.assertGreater(int(self.plan[key][0]["segments"]), 0)       # the segments are there as well
            e = L.unbroken(self.JOB)[key]
            self.assertEqual(int(l["peak_ram_mib"]), L.peak_ram_mib(e["vmpeak_mib"], e["rss_mib"]))
            self.assertGreater(e["vmpeak_mib"], 0)
            self.assertGreaterEqual(int(l["timeout_seconds"]), min(L.TIME_MARGIN * e["wall_s"], L.CAP_S))
            self.assertGreater(int(l["timeout_seconds"]), e["wall_s"])
        # the one task the 2x time margin does not hold for: the 18,000 s run is at the cap
        self.assertEqual([k for k, e in L.unbroken(self.JOB).items() if L.TIME_MARGIN * e["wall_s"] > L.CAP_S], [("110B-C-3200VL-poor", "file")])

    def test_task_resources_are_limits_tsv_and_the_envelope_covers_them(self):
        s = self.spec
        for t in s["tasks"]:
            l = self.lim[t["id"][len("conformance/"):]]
            self.assertEqual(t["resources"], dict(peak_ram_mib=int(l["peak_ram_mib"]), timeout_seconds=int(l["timeout_seconds"]),
                                                  scratch_mib=int(l["scratch_mib"])))
        for k in ("peak_ram_mib", "timeout_seconds", "scratch_mib"):
            self.assertEqual(s["resources"][k], max(t["resources"][k] for t in s["tasks"]))

    def test_limits_follow_the_measurements(self):
        ev = L.read_evidence(self.JOB)
        planned = [l for parts in self.plan.values() for l in parts]
        self.assertEqual(set(ev), {(l["class"], l["rx_path"]) for l in planned})   # no unused, none missing
        for l in planned:
            e = ev[l["class"], l["rx_path"]]
            if l["family"] == "serial" and l["rx_path"] == "file":
                e = dict(e, rss_mib=max(e["rss_mib"], L.SERIAL_FILE_CLUSTER_RSS_MIB.get(self.JOB.name, 0)))
            self.assertEqual(e["seconds"], int(l["segment_s"]), l["task"])           # measured at the length that runs
            space, rss, wall, peak = e["vmpeak_mib"], e["rss_mib"], e["wall_s"], int(l["peak_ram_mib"])
            self.assertGreaterEqual(peak + 256, L.MEM_MARGIN * space, l["task"])      # RLIMIT_AS
            self.assertGreaterEqual(peak, L.MEM_MARGIN * rss, l["task"])             # resident
            self.assertLess(peak - 64, max(L.MEM_MARGIN * rss, L.MEM_MARGIN * space - 256), l["task"])
            self.assertEqual(peak % 64, 0)
            self.assertGreaterEqual(int(l["timeout_seconds"]), min(L.JOB_TIME_MARGIN.get(self.JOB.name, L.TIME_MARGIN) * wall, L.CAP_S), l["task"])
            self.assertLessEqual(int(l["timeout_seconds"]), 3600, l["task"])
            self.assertLessEqual(2 * wall, 3600, l["task"])               # a host twice as slow still ends within the hour
            self.assertLessEqual(int(l["scratch_mib"]), 8192)             # general_job.X86_LIMITS

    def test_memory_formula(self):
        self.assertEqual(L.peak_ram_mib(vmpeak=1525, rss=865), 1600)      # address space rules: 1.2 x 1525 - 256
        self.assertEqual(L.peak_ram_mib(vmpeak=500, rss=865), 1088)       # resident rules: 1.2 x 865

    def test_memory_target(self):
        """Every task asks 1,500 MiB or less but the ones whose measurement needs more."""
        ev = L.read_evidence(self.JOB)
        for l in self.lim.values():
            if int(l["peak_ram_mib"]) > L.TARGET_MEM_MIB:
                e = L.unbroken(self.JOB).get((l["row"], l["rx_path"])) if "unbroken" in l["flags"] else ev[l["class"], l["rx_path"]]
                self.assertGreater(L.peak_ram_mib(e["vmpeak_mib"], e["rss_mib"]), L.TARGET_MEM_MIB - 64, l["task"])

    def test_one_commit_one_command_x86(self):
        s = self.spec
        commit = L.commit(self.JOB)
        self.assertRegex(commit, "^[0-9a-f]{40}$")
        self.assertEqual(s["source"]["git_commit"], commit)
        self.assertNotIn(commit, s["commands"]["conformance"]["argv"])      # the task carries no commit; the bundle does
        self.assertEqual(s["commands"]["conformance"]["argv"],
                         ["/usr/bin/python3", "-I", "full_task.py", "{task_id}", "{seed}", "{attempt_dir}", "{work_dir}"])
        self.assertEqual((s["build"]["architecture"], s["target"]["architecture"]), ("x86_64", "x86_64"))
        self.assertEqual(len(s["build"]["binaries"]), 8)
        self.assertIn("build/bM/bin/m110_lan", s["build"]["binaries"])
        self.assertEqual(s["smoke"]["task"], "conformance/110D-D-wid10L-doppler-shift-p75/d1c1")
        self.assertEqual(s["tasks"][[t["id"] for t in s["tasks"]].index(SMOKE)]["id"], SMOKE)

    def test_loopback_network_is_exactly_the_serial_stream_tasks(self):
        want = {"conformance/" + k for k, l in self.lim.items() if l["family"] == "serial" and l["rx_path"] == "stream"}
        self.assertEqual(len(want), 33 * 9)
        want &= set(self.ids)
        got = {t["id"] for t in self.spec["tasks"] if "network" in t}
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


class ReplacementJob(Job):
    """modem-110-full-x86-2: every task of the plan the first job has not verified, serial file limits from the
    cluster."""
    JOB, COUNT = FIRST_REPLACEMENT, 1375

    def test_verified_tasks_are_left_out_except_the_smoke(self):
        ids = {t["id"] for t in self.spec["tasks"]}
        self.assertEqual(len(self.verified), 62)
        self.assertEqual(ids & set(self.verified), {SMOKE})
        self.assertEqual(ids | set(self.verified), {"conformance/" + k for k in self.lim})
        self.assertEqual(self.spec["smoke"]["task"], SMOKE)

    def test_verified_tasks_carry_the_first_jobs_limits(self):
        old = L.read_limits(HERE / "limits.tsv")
        for task, v in self.verified.items():
            self.assertEqual(v["peak_ram_mib"], old[task[len("conformance/"):]]["peak_ram_mib"], task)
            self.assertRegex(v["received_sha256"], "^[0-9a-f]{64}$")

    def test_only_the_serial_file_memory_limits_differ_from_the_first_job(self):
        old = L.read_limits(HERE / "limits.tsv")
        self.assertEqual(list(old), list(self.lim))
        changed = []
        for k, l in self.lim.items():
            diff = {f for f in L.HEADER if l[f] != old[k][f]}
            if l["family"] == "serial" and l["rx_path"] == "file":
                self.assertEqual((l["peak_ram_mib"], diff - {"est_peak_mib"}), ("1408", {"peak_ram_mib"}), k)
                changed.append(k)
            else:
                self.assertEqual(diff, set(), k)
        self.assertEqual(len(changed), 297)

    def test_same_commit_and_binaries_as_the_first_job(self):
        old = yaml.safe_load((HERE / "job.yaml").read_bytes())
        self.assertEqual(self.spec["source"], old["source"])
        self.assertEqual(self.spec["build"], old["build"])


@unittest.skipUnless((PIN_62 / "job.yaml").is_file(), "modem-110-full-x86-3 has no job.yaml yet")
class Pin62Job(Job):
    """modem-110-full-x86-3: the whole plan at its own modem pin, nothing taken over."""
    JOB, COUNT = PIN_62, 1436

    def test_nothing_is_taken_over_and_the_pin_is_its_own(self):
        self.assertEqual(self.verified, {})
        self.assertEqual(L.pin_dir(PIN_62), PIN_62)
        self.assertNotEqual(L.commit(PIN_62), L.commit(HERE))
        self.assertEqual({t["id"] for t in self.spec["tasks"]}, {"conformance/" + k for k in L.read_limits(HERE / "limits.tsv")})

    def test_serial_file_tasks_take_the_cluster_peak(self):
        got = {l["peak_ram_mib"] for l in self.lim.values() if l["family"] == "serial" and l["rx_path"] == "file"}
        self.assertEqual(got, {"1408"})


class PinFiles(unittest.TestCase):
    """A job with its own modem_commit.txt has its own pin files; the two finished jobs use this directory's."""

    def test_the_finished_jobs_use_this_directory(self):
        for job in (HERE, FIRST_REPLACEMENT):
            self.assertEqual(L.pin_dir(job), HERE)
            self.assertEqual(L.commit(job), "b9ffb652bd8b4da0e5d90db304fcd5d8874667a1")
            self.assertEqual(L.unbroken(job), L.UNBROKEN)
            self.assertEqual(yaml.safe_load((job / "job.yaml").read_bytes())["source"]["git_commit"], L.commit(job))

    def test_their_files_are_written_byte_for_byte_again(self):
        import gen_job as G
        for job in (HERE, FIRST_REPLACEMENT):
            text = (job / "job.yaml").read_text()
            old = yaml.safe_load(text)
            pins = dict(bundle=old["bundle"], static_only=old["build"]["static_only"], binaries=old["build"]["binaries"])
            header = "".join(l + "\n" for l in text.splitlines() if l.startswith("#"))
            self.assertEqual(header + yaml.safe_dump(G.spec(pins, job), sort_keys=False, width=100), text)
            self.assertEqual((job / "limits.tsv").read_text(), L.render(job))

    def test_a_job_with_its_own_commit_file_uses_its_own_tables(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as d:
            job = Path(d).resolve() / "job"
            job.mkdir()
            self.assertEqual(L.pin_dir(job), HERE)
            (job / "modem_commit.txt").write_text("a" * 40 + "\n")
            self.assertEqual((L.pin_dir(job), L.commit(job)), (job, "a" * 40))
            self.assertRaises(FileNotFoundError, L.read_table, job)          # never another pin's table


if __name__ == "__main__":
    unittest.main(verbosity=2)
