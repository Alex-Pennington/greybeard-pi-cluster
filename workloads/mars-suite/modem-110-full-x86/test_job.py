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
        cls.pad = {r for r, l in cls.lim.items() if l["rx_path"] == "file" and int(l["timeout_seconds"]) == L.APPC_FADING_MIN_S}

    def test_limits_file_is_what_limits_py_writes(self):
        self.assertEqual((HERE / "limits.tsv").read_text(), L.render())

    def test_182_tasks_two_per_row_seed_1(self):
        s = self.spec
        want = [(r, "file") for r in self.rows] + [(r, "stream") for r in self.rows]
        got = [(t["params"]["row"], t["params"]["rx_path"]) for t in s["tasks"]]
        self.assertEqual(sorted(got), sorted(want))                  # every row on both paths, once
        # Dispatch order: a canary (the first longest-duration row of each family on each path),
        # then the rest longest first by est_wall_s (gen_job.order).
        lim = {(l["row"], l["rx_path"]): l for l in self.lim.values()}
        longest = max(int(l["duration_s"]) for l in self.lim.values())
        keys = {(l["family"], l["rx_path"]) for l in self.lim.values() if int(l["duration_s"]) == longest}
        head = got[:len(keys)]
        self.assertEqual({(lim[k]["family"], lim[k]["rx_path"]) for k in head}, keys)
        self.assertTrue(all(int(lim[k]["duration_s"]) == longest for k in head))
        walls = [float(lim[k]["est_wall_s"]) for k in got[len(keys):]]
        self.assertEqual(walls, sorted(walls, reverse=True))
        self.assertEqual((len(self.rows), len(s["tasks"]), len({t["id"] for t in s["tasks"]})), (91, 182, 182))
        for t in s["tasks"]:
            name = t["params"]["row"] + ("__stream" if t["params"]["rx_path"] == "stream" else "")
            self.assertEqual((t["seed"], t["group"], t["id"]), (1, "conformance", f"conformance/{name}/d1c1"))
            self.assertEqual(t["id"][len("conformance/"):-len("/d1c1")], name)
        self.assertEqual(sorted(self.lim), sorted(t["id"].split("/")[1] for t in s["tasks"]))

    def test_task_resources_are_limits_tsv_and_the_envelope_covers_them(self):
        s = self.spec
        for t in s["tasks"]:
            l = self.lim[t["id"].split("/")[1]]
            self.assertEqual((l["row"], l["rx_path"]), (t["params"]["row"], t["params"]["rx_path"]))
            self.assertEqual(t["resources"], dict(peak_ram_mib=int(l["peak_ram_mib"]), timeout_seconds=int(l["timeout_seconds"]),
                                                  scratch_mib=int(l["scratch_mib"])))
        for k in ("peak_ram_mib", "timeout_seconds", "scratch_mib"):
            self.assertEqual(s["resources"][k], max(t["resources"][k] for t in s["tasks"]))

    def test_margins_and_caps(self):
        for r, l in self.lim.items():
            mem, wall = int(l["est_peak_mib"]), int(l["est_wall_s"])
            self.assertLessEqual(int(l["peak_ram_mib"]), L.CAP_MEM_MIB)
            self.assertLessEqual(int(l["timeout_seconds"]), L.CAP_S)
            self.assertLessEqual(int(l["scratch_mib"]), 8192)                  # general_job.X86_LIMITS
            if "tight-mem" not in l["flags"]:
                self.assertGreaterEqual(int(l["peak_ram_mib"]), mem * L.MEM_MARGIN)
            if "tight-time" not in l["flags"] and l["task"] not in self.pad:
                self.assertGreaterEqual(int(l["timeout_seconds"]), wall * L.TIME_MARGIN)
        self.assertEqual([r for r, l in self.lim.items() if "over" in l["flags"]], [])

    def test_appc_poor_18000_s_file_timeout_is_36000(self):
        poor = [r for r, l in self.lim.items() if l["family"] == "appc" and l["duration_s"] == "18000" and l["rx_path"] == "file"]
        self.assertEqual(len(poor), 10)
        for r in poor:
            self.assertEqual(int(self.lim[r]["timeout_seconds"]), 36000)
        for r, l in self.lim.items():
            if l["family"] == "appd":
                self.assertLessEqual(int(l["timeout_seconds"]), 14400 if l["rx_path"] == "stream" else 7260)

    def test_file_task_limits_are_the_intake_limits(self):
        """The file path keeps the limits accepted at intake (PR #22 at 25a1a1f); the table of README "Limits" anchors them."""
        want = {"110A-2400L-1fixed": (12288, 36000, 640), "110A-2400L-2f-2ms-5hz": (12288, 36000, 640),
                "110B-C-9600VL-awgn": (2944, 1500, 256), "110B-C-9600VL-doppler-sweep": (2944, 6180, 256),
                "110B-C-9600VL-doppler-shift-p75": (384, 600, 64), "110D-D-wid10L-doppler-shift-p75": (384, 180, 64),
                "110D-D-static-3k-wid2L": (640, 300, 64), "110D-D-wid10L-awgn": (2944, 1500, 256),
                "110D-C-9600VL-poor": (14208, 36000, 1088), "110D-D-wid10L-poor": (14208, 7260, 1088)}
        for row, (mem, secs, scratch) in want.items():
            l = self.lim[row]
            self.assertEqual((int(l["peak_ram_mib"]), int(l["timeout_seconds"]), int(l["scratch_mib"])), (mem, secs, scratch), row)

    def test_stream_fit_lies_at_or_above_every_measured_point(self):
        """evidence_stream.tsv: row, rx_path, seconds, signal_s, wall_s, peak_mib, scratch_mib, result."""
        pts = [l.split("\t") for l in (HERE / "evidence_stream.tsv").read_text().splitlines() if l and not l.startswith("#")]
        self.assertGreaterEqual(len({p[0] for p in pts if p[1] == "stream"}), 8)
        table = {r: f for r, f, _ in L.read_table()}
        for row, path, secs, sig, wall, peak, scratch, result in pts:
            if path != "stream":
                continue
            fam = table[row]
            key = L.stream_wall_key(row, fam)
            sig, a, b, c, d = float(sig), *L.STREAM_MEM[fam], *L.STREAM_WALL[key]
            self.assertGreaterEqual(a + b * sig, float(peak), f"{row} {secs} s memory")
            self.assertGreaterEqual(c + d * sig, float(wall), f"{row} {secs} s wall")
            self.assertGreaterEqual(L.STREAM_DISK_KB_PER_S * sig / 1024, float(scratch), f"{row} {secs} s scratch")

    def test_stream_limits_follow_the_fit(self):
        for r in self.rows:
            f, s = self.lim[r], self.lim[r + "__stream"]
            self.assertEqual((s["family"], s["duration_s"]), (f["family"], f["duration_s"]))
            sig = int(s["duration_s"]) + L.LEAD_TAIL_S
            self.assertEqual(int(s["est_peak_mib"]), round(L.STREAM_MEM[s["family"]][0] + L.STREAM_MEM[s["family"]][1] * sig))
            self.assertGreaterEqual(int(s["scratch_mib"]), L.STREAM_DISK_KB_PER_S * sig / 1024 * 1.5)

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
        self.assertIn(s["smoke"]["task"], [t["id"] for t in s["tasks"]])

    def test_serial_limits_cover_the_measured_address_space(self):
        """evidence_vmpeak.tsv scaled in proportion to 3,611 s fits RLIMIT_AS (peak_ram_mib + 256) in every edition; so does the wall."""
        points = [l.split("\t") for l in (HERE / "evidence_vmpeak.tsv").read_text().splitlines() if not l.startswith("#")]
        checked = 0
        for row, path, _, signal, _, vmpeak, _, wall, _, _ in points:
            if "-C-" in row or "-D-" in row or float(signal) < 440:
                continue                           # short runs overstate the slope: part of the peak is fixed
            for edition in "ABD":
                l = self.lim[f"110{edition}-{row.split('-', 1)[1]}" + ("__stream" if path == "stream" else "")]
                scale = 3611 / float(signal)
                space = int(l["peak_ram_mib"]) + 256
                self.assertLessEqual(float(vmpeak) * scale, space, l["task"])
                self.assertLessEqual(float(wall) * scale, int(l["timeout_seconds"]), l["task"])
                checked += 1
        self.assertGreaterEqual(checked, 36)

    def test_loopback_network_is_exactly_the_33_serial_stream_tasks(self):
        table = {r: f for r, f, _ in L.read_table()}
        want = {f"conformance/{r}__stream/d1c1" for r, f in table.items() if f == "serial"}
        got = {t["id"] for t in self.spec["tasks"] if "network" in t}
        self.assertEqual(len(want), 33)
        self.assertEqual(got, want)
        for t in self.spec["tasks"]:
            if "network" in t:
                self.assertEqual(t["network"], "loopback")
                self.assertEqual(t["params"]["rx_path"], "stream")
        # the receiver is m110_lan exactly for these tasks
        self.assertEqual({l["task"] for l in self.lim.values() if l["rx_path"] == "stream" and l["family"] == "serial"},
                         {i.split("/")[1] for i in want})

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
