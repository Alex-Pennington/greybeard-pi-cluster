"""Offline tests: per-task resources and memory-packed x86 hosts (MANAGEMENT.md, x86 worker class).

Per-task `resources` in a manifest, the host memory budget and task cap, admission by declared
peak memory, the unit sized from each task, the gate's budget refusal, long tasks that run
detached and are polled, and the no-retry rule for a long task that times out. PR #22's shape
(91 tasks, 384 MiB to 13 GiB, up to 6 h) and PR #19's as submitted (4,752 tasks, 512 MiB, 1800 s)
are checked against the real loader.
"""
import collections
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import general_job as job  # noqa: E402
import spool  # noqa: E402
import test_x86 as t86  # noqa: E402
import test_x86_bundle as base  # noqa: E402
import test_x86_gate as gate_tests  # noqa: E402
import x86  # noqa: E402
import x86_general  # noqa: E402
import x86_lane  # noqa: E402
import x86_gate  # noqa: E402
import x86_hosts  # noqa: E402
from test_general_job import NAME, dump, issue1_shaped  # noqa: E402

# PR #22's profiles: (peak_ram_mib, scratch_mib, timeout_seconds), cycled over the tasks.
DISK = dict(scratch_kib=100 << 20, scratch_total_kib=200 << 20)
PROFILES = ((8000, 640, 1860), (2944, 256, 2220), (13312, 1088, 21600), (384, 64, 180), (640, 64, 180))


def own(peak, scratch, seconds):
    return dict(peak_ram_mib=peak, timeout_seconds=seconds, scratch_mib=scratch)


def pr22_shaped():
    """91 tasks, each with its own limits, under an envelope of the largest of each."""
    spec = base.x86_shaped(tasks=91)
    spec["resources"].update(peak_ram_mib=13312, scratch_mib=1088, timeout_seconds=21600)
    for index, task in enumerate(spec["tasks"]):
        task["resources"] = own(*PROFILES[index % len(PROFILES)])
    return spec


def pr19_shaped():
    """PR #19 as submitted: 4,752 tasks under 512 MiB, 512 MiB scratch and 1800 s each."""
    spec = base.x86_shaped(tasks=1)
    spec["tasks"] = [dict(id=f"B-{i:04d}.x", group="smoke", seed=[1, 1], params=dict(row=f"r{i}", seconds=30))
                     for i in range(4752)]
    spec["smoke"]["task"] = spec["tasks"][0]["id"]
    spec["commands"] = {"smoke": spec["commands"]["smoke"]}
    spec["resources"].update(peak_ram_mib=512, scratch_mib=512, timeout_seconds=1800, output_mib=16,
                             min_available_mib=640)
    return spec


class PerTaskResources(unittest.TestCase):
    def test_pr22_checks_ok_under_the_new_limits(self):
        spec = job.load(dump(pr22_shaped()))
        self.assertEqual(len(spec["tasks"]), 91)
        limits = [job.task_limits(spec, t) for t in spec["tasks"]]
        self.assertEqual(max(l["peak_ram_mib"] for l in limits), 13312)
        self.assertEqual(max(l["timeout_seconds"] for l in limits), 21600)
        self.assertGreater(sum(l["timeout_seconds"] > job.NO_RETRY_SECONDS for l in limits), 0)

    def test_pr19_as_submitted_checks_ok_under_the_new_limits(self):
        spec = job.load(dump(pr19_shaped()))
        self.assertEqual((len(spec["tasks"]), spec["resources"]["peak_ram_mib"],
                          spec["resources"]["timeout_seconds"]), (4752, 512, 1800))
        self.assertTrue(all("resources" not in t for t in spec["tasks"]))
        # Without a task key, every task runs under the top-level resources, as before.
        self.assertEqual(job.task_limits(spec, spec["tasks"][0]),
                         {k: spec["resources"][k] for k in job.LIMITS})

    def test_the_check_command_accepts_both_manifests(self):
        with tempfile.TemporaryDirectory() as folder:
            for label, spec, count in (("pr22", pr22_shaped(), 91), ("pr19", pr19_shaped(), 4752)):
                path = Path(folder, label + ".yaml")
                path.write_bytes(dump(spec))
                done = subprocess.run([sys.executable, "-B", str(HERE / "general_job.py"), "check", str(path)],
                                      capture_output=True, text=True, timeout=120)
                with self.subTest(label):
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertEqual(json.loads(done.stdout)["tasks"], count)

    def test_plain_small_tasks_pack_under_a_small_budget(self):
        # The old fixed unit's own limits (448 MiB, 200 s) remain a valid manifest.
        spec = base.x86_shaped()
        self.assertEqual(spec["resources"]["peak_ram_mib"], 448)
        job.load(dump(spec))

    def bad(self, change, text="Per-task resources"):
        spec = pr22_shaped()
        change(spec["tasks"][2]["resources"] if callable(change) is False else spec)
        return spec

    def test_a_task_carries_exactly_the_three_keys(self):
        cases = {
            "an extra key": lambda r: r.update(output_mib=1),
            "min_available_mib": lambda r: r.update(min_available_mib=640),
            "cpus": lambda r: r.update(cpus=1),
            "missing peak_ram_mib": lambda r: r.pop("peak_ram_mib"),
            "missing timeout_seconds": lambda r: r.pop("timeout_seconds"),
            "missing scratch_mib": lambda r: r.pop("scratch_mib"),
            "empty": lambda r: r.clear(),
        }
        for label, change in cases.items():
            spec = pr22_shaped()
            change(spec["tasks"][2]["resources"])
            with self.subTest(label), self.assertRaises(ValueError) as error:
                job.load(dump(spec))
            self.assertIn("Per-task resources: exactly", str(error.exception))
        for value in (None, [], "x", 5, [("peak_ram_mib", 16)]):
            spec = pr22_shaped()
            spec["tasks"][2]["resources"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                job.load(dump(spec))

    def test_each_value_is_an_integer_inside_the_envelope(self):
        spec = pr22_shaped()
        envelope = spec["resources"]
        start = dict(spec["tasks"][2]["resources"])
        for key in ("peak_ram_mib", "timeout_seconds", "scratch_mib"):
            top = dict(start, **{key: envelope[key]})
            spec["tasks"][2]["resources"] = top
            job.load(dump(spec))                                   # Exactly the envelope is fine.
            for value in (envelope[key] + 1, 0, -1, True, 1.5, "7", None):
                spec["tasks"][2]["resources"] = dict(top, **{key: value})
                with self.subTest(key=key, value=value), self.assertRaises(ValueError) as error:
                    job.load(dump(spec))
                self.assertIn("Per-task resources", str(error.exception))
        floors = dict(peak_ram_mib=16, timeout_seconds=1, scratch_mib=1)
        for key, low in floors.items():
            top = dict(own(*PROFILES[0]), **{key: low})
            spec["tasks"][2]["resources"] = top
            job.load(dump(spec))                                   # The floor is fine.
            spec["tasks"][2]["resources"] = dict(top, **{key: low - 1})
            with self.subTest(key=key), self.assertRaises(ValueError):
                job.load(dump(spec))

    def test_the_envelope_is_the_ceiling_not_the_global_limit(self):
        spec = pr22_shaped()
        spec["resources"]["peak_ram_mib"] = 8000      # A 13,312 MiB task no longer fits.
        with self.assertRaises(ValueError):
            job.load(dump(spec))

    def test_the_envelope_itself_stays_within_the_x86_ceilings(self):
        for key, ceiling in (("peak_ram_mib", 24576), ("scratch_mib", 8192), ("timeout_seconds", 43200)):
            spec = pr22_shaped()
            spec["resources"][key] = ceiling
            job.load(dump(spec))
            spec["resources"][key] = ceiling + 1
            with self.subTest(key=key), self.assertRaises(ValueError) as error:
                job.load(dump(spec))
            self.assertIn("Resource limits", str(error.exception))

    def test_other_resource_keys_stay_global(self):
        spec = pr22_shaped()
        spec["resources"]["output_mib"] = 17
        self.assertRaises(ValueError, job.load, dump(spec))
        spec = pr22_shaped()
        spec["resources"]["min_available_mib"] = 901
        self.assertRaises(ValueError, job.load, dump(spec))

    def test_an_arm64_manifest_rejects_the_key(self):
        spec = issue1_shaped()
        spec["tasks"][1]["resources"] = own(400, 64, 100)
        with self.assertRaises(ValueError) as error:
            job.load(dump(spec))
        self.assertIn("Per-task resources are for x86_64 manifests", str(error.exception))
        spec["tasks"][1]["resources"] = {}
        self.assertRaises(ValueError, job.load, dump(spec))
        del spec["tasks"][1]["resources"]
        job.load(dump(spec))
        # And an arm64 manifest keeps the Pi ceilings.
        for key, value in (("peak_ram_mib", 641), ("timeout_seconds", 3601), ("scratch_mib", 1025)):
            spec = issue1_shaped()
            spec["resources"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                job.load(dump(spec))

    def test_a_task_limit_is_its_own_or_the_envelope(self):
        spec = job.load(dump(pr22_shaped()))
        by_id = {t["id"]: t for t in spec["tasks"]}
        small = job.task_limits(spec, spec["tasks"][3])
        self.assertEqual((small["peak_ram_mib"], small["scratch_mib"], small["timeout_seconds"]), (384, 64, 180))
        self.assertEqual((small["output_mib"], small["min_available_mib"]),
                         (spec["resources"]["output_mib"], spec["resources"]["min_available_mib"]))
        self.assertEqual(set(small), set(job.LIMITS))
        plain = dict(by_id[spec["tasks"][0]["id"]])
        del plain["resources"]
        self.assertEqual(job.task_limits(spec, plain)["peak_ram_mib"], 13312)
        row = job.assignment("x86-munin.1", spec["tasks"][3], spec, dict(boot="b"))
        self.assertEqual(row["limits"], small)


def receipt(assignment, **changes):
    """A passing receipt row for assignment, then changes applied."""
    row = dict(name=assignment["name"], boot=assignment["boot"], task=assignment["task"], key=assignment["key"],
               argv=assignment["argv"], bundle=assignment.get("bundle"), arch="x86_64", exit=0, affinity=[0],
               rss_kib=1000, wall=2.0, polls=3, output_bytes=10, tolerate_power=False,
               samples=[base.SAMPLE, base.SAMPLE], landlock_abi=6, scope="signal")
    row.update(changes)
    return row


class PerTaskReceipts(unittest.TestCase):
    def setUp(self):
        self.spec = job.load(dump(pr22_shaped()))
        self.spec["smoke"]["task"] = "other"
        self.small = job.assignment("x86-munin.0", self.spec["tasks"][3], self.spec, dict(boot="b"))   # 384 MiB, 180 s
        self.big = job.assignment("x86-munin.0", self.spec["tasks"][2], self.spec, dict(boot="b"))     # 13312 MiB

    def test_a_task_is_judged_against_its_own_peak_memory(self):
        job.metrics(receipt(self.small, rss_kib=384 * 1024), self.small, self.spec)
        for kib in (384 * 1024 + 1, 8000 * 1024):    # Inside the envelope, over this task's own.
            with self.subTest(kib=kib), self.assertRaises(ValueError) as error:
                job.metrics(receipt(self.small, rss_kib=kib), self.small, self.spec)
            self.assertIn("Resource or time limit", str(error.exception))
        job.metrics(receipt(self.big, rss_kib=13312 * 1024), self.big, self.spec)
        self.assertRaises(ValueError, job.metrics, receipt(self.big, rss_kib=13312 * 1024 + 1), self.big, self.spec)

    def test_a_task_is_judged_against_its_own_timeout(self):
        job.metrics(receipt(self.small, wall=180.0), self.small, self.spec)
        self.assertRaises(ValueError, job.metrics, receipt(self.small, wall=180.5), self.small, self.spec)
        job.metrics(receipt(self.big, wall=21600.0), self.big, self.spec)
        self.assertRaises(ValueError, job.metrics, receipt(self.big, wall=21600.5), self.big, self.spec)

    def test_output_stays_global(self):
        limit = self.spec["resources"]["output_mib"] << 20
        job.metrics(receipt(self.small, output_bytes=limit), self.small, self.spec)
        self.assertRaises(ValueError, job.metrics, receipt(self.small, output_bytes=limit + 1), self.small, self.spec)

    def test_verify_refuses_limits_the_manifest_does_not_give_the_task(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "r.zip")
            row = receipt(self.small)
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("attempt/exit", "0\n")
                z.writestr("metrics.json", json.dumps(row))
            wide = dict(self.small, limits=dict(self.small["limits"], peak_ram_mib=13312))
            with self.assertRaises(ValueError) as error:
                job.verify(path, wide, self.spec, Path(folder, "bundle"))
            self.assertIn("Limits differ from the manifest", str(error.exception))
            with patch.object(job, "sandbox", return_value=0), \
                    patch.object(job, "staged_bundle", return_value=Path(folder)), \
                    patch.object(job, "STAGE", Path(folder)):
                self.assertEqual(job.verify(path, self.small, self.spec, Path(folder, "bundle"))["task"],
                                 self.small["task"])

    def test_only_an_x86_receipt_that_says_timeout_is_a_timeout(self):
        timed = receipt(self.big, failure="ValueError", reason="Timeout")
        with self.assertRaises(job.TimedOut):
            job.metrics(timed, self.big, self.spec)
        self.assertTrue(issubclass(job.TimedOut, ValueError))
        for change in (dict(reason="Scratch"), dict(task="another"), dict(key="z" * 32)):
            row = dict(timed, **change)
            with self.subTest(change=change):
                with self.assertRaises(ValueError) as error:
                    job.metrics(row, self.big, self.spec)
                self.assertNotIsInstance(error.exception, job.TimedOut)
        job.metrics(dict(timed, failure=None), self.big, self.spec)      # No failure: an ordinary receipt.
        pi = job.load(dump(issue1_shaped()))
        spec_row = job.assignment("gb-a", pi["tasks"][1], pi, dict(boot="b"))
        row = receipt(spec_row, failure="ValueError", reason="Timeout", arch="aarch64")
        with self.assertRaises(ValueError) as error:
            job.metrics(row, spec_row, pi)
        self.assertNotIsInstance(error.exception, job.TimedOut)


class Records(unittest.TestCase):
    """The optional memory budget and task cap, and what they derive to."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.pool = Path(folder.name)
        patcher = patch.object(x86_hosts, "POOL", self.pool)
        patcher.start()
        self.addCleanup(patcher.stop)
        x86_hosts.add("x86-munin", "munin.internal", "op", "/k", 4, True, key=t86.key())

    def rec(self):
        return x86_hosts.records()[0]

    def test_old_records_stay_valid_and_unset(self):
        rec = self.rec()
        self.assertNotIn("mem_budget_mib", rec)
        self.assertNotIn("max_tasks", rec)
        self.assertEqual(x86_hosts.check(dict(rec)), rec)
        self.assertEqual(x86_hosts.OPTIONAL, {"mem_budget_mib", "max_tasks", "controller", "loopback"})

    def test_set_and_clear(self):
        out = x86_hosts.update("x86-munin", mem_budget=24576, max_tasks=6)
        self.assertEqual((out["mem_budget_mib"], out["max_tasks"]), (24576, 6))
        self.assertEqual((self.rec()["mem_budget_mib"], self.rec()["max_tasks"]), (24576, 6))
        self.assertEqual(self.rec()["slots"], 4)                      # The synthetic cap is its own.
        self.assertEqual(oct((self.pool / "x86/hosts/x86-munin.json").stat().st_mode & 0o777), "0o600")
        x86_hosts.update("x86-munin", mem_budget="auto")
        self.assertNotIn("mem_budget_mib", self.rec())
        self.assertEqual(self.rec()["max_tasks"], 6)
        x86_hosts.update("x86-munin", max_tasks="auto")
        self.assertNotIn("max_tasks", self.rec())
        x86_hosts.update("x86-munin", mem_budget="auto", max_tasks="auto")     # Idempotent.
        x86_hosts.update("x86-munin", slots=3)                                  # Others leave them alone.
        x86_hosts.update("x86-munin", mem_budget=1000)
        x86_hosts.update("x86-munin", enable=True)
        self.assertEqual(self.rec()["mem_budget_mib"], 1000)

    def test_bad_values_are_refused(self):
        for field, values in (("mem_budget", (255, 0, -5, (1 << 20) + 1, True, 1.5, "big")),
                              ("max_tasks", (0, 17, -1, True, 2.5, "many"))):
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    x86_hosts.update("x86-munin", **{field: value})
        x86_hosts.update("x86-munin", mem_budget=256, max_tasks=16)
        x86_hosts.update("x86-munin", mem_budget=1 << 20, max_tasks=1)
        rec = dict(self.rec(), unknown=1)
        self.assertRaises(ValueError, x86_hosts.check, rec)
        self.assertEqual(self.rec()["mem_budget_mib"], 1 << 20)       # Nothing half written.

    def test_the_command_line_sets_and_clears(self):
        with patch("builtins.print") as shown:
            x86.main(["set", "x86-munin", "--mem-budget", "24576", "--max-tasks", "6"])
        self.assertEqual(json.loads(shown.call_args[0][0])["mem_budget_mib"], 24576)
        self.assertEqual((self.rec()["mem_budget_mib"], self.rec()["max_tasks"]), (24576, 6))
        with patch("builtins.print"):
            x86.main(["set", "x86-munin", "--mem-budget", "auto", "--max-tasks", "auto"])
        self.assertNotIn("mem_budget_mib", self.rec())
        with patch("builtins.print"), self.assertRaises(SystemExit):
            x86.main(["set", "x86-munin", "--mem-budget", "lots"])

    def test_derived_values_come_from_the_probe_snapshot(self):
        rec = self.rec()
        munin = dict(kib=32634180, cpus=8)          # Measured on Munin, 2026-12-21.
        self.assertEqual(x86_hosts.effective(rec, munin), (31869 - 6373, 6))
        saga = dict(kib=16238644, cpus=6)
        self.assertEqual(x86_hosts.effective(rec, saga), (15858 - 4096, 4))
        for row, want in ((dict(kib=8 << 20, cpus=2), (8192 - 4096, 1)),      # The 4 GiB floor applies.
                          (dict(kib=20 << 20, cpus=1), (20480 - 4096, 1)),    # At least one task.
                          (dict(kib=64 << 20, cpus=64), (65536 - 13107, 16)),  # At most MAX_SLOTS.
                          (dict(kib=40 << 20, cpus=18), (40960 - 8192, 16))):
            with self.subTest(row=row):
                self.assertEqual(x86_hosts.effective(rec, row), want)
        for row in (None, {}, dict(kib="x", cpus=8), dict(kib=None, cpus=None), dict(kib=0, cpus=0)):
            self.assertEqual(x86_hosts.effective(rec, row), (0, 1), row)

    def test_a_record_value_wins_over_the_derived_one(self):
        rec = dict(self.rec(), mem_budget_mib=24576, max_tasks=5)
        self.assertEqual(x86_hosts.effective(rec, dict(kib=32634180, cpus=8)), (24576, 5))
        self.assertEqual(x86_hosts.effective(rec, {}), (24576, 5))
        half = dict(self.rec(), max_tasks=3)
        self.assertEqual(x86_hosts.effective(half, dict(kib=32634180, cpus=8)), (31869 - 6373, 3))

    def test_a_controller_host_derives_nothing(self):
        saga = dict(self.rec(), name="x86-saga", controller=True)
        row = dict(kib=16238644, cpus=6)
        self.assertEqual(x86_hosts.effective(saga, row), (0, 0))
        self.assertEqual(x86_hosts.effective(dict(saga, mem_budget_mib=6144), row), (6144, 0))
        self.assertEqual(x86_hosts.effective(dict(saga, max_tasks=2), row), (0, 2))
        self.assertEqual(x86_hosts.effective(dict(saga, mem_budget_mib=6144, max_tasks=2), row), (6144, 2))
        self.assertEqual(x86_hosts.effective(self.rec(), row), (15858 - 4096, 4))      # Others still derive.
        self.assertEqual(x86_hosts.effective(dict(self.rec(), controller=False), row), (15858 - 4096, 4))

    def test_the_controller_flag_is_set_and_cleared(self):
        x86_hosts.update("x86-munin", controller=True)
        self.assertIs(self.rec()["controller"], True)
        x86_hosts.update("x86-munin", slots=2)
        self.assertIs(self.rec()["controller"], True)
        x86_hosts.update("x86-munin", controller=False)
        self.assertNotIn("controller", self.rec())
        for bad in (False, 1, "yes", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                x86_hosts.check(dict(self.rec(), controller=bad))
        with patch("builtins.print"):
            x86.main(["set", "x86-munin", "--controller"])
            self.assertIs(self.rec()["controller"], True)
            x86.main(["set", "x86-munin", "--not-controller"])
            self.assertNotIn("controller", self.rec())
            x86.main(["set", "x86-munin", "--slots", "3"])
            self.assertNotIn("controller", self.rec())

    def test_the_proposed_hosts_derive_sensibly(self):
        # The values proposed for Munin, Gangleri and Saga (MANAGEMENT.md) against their probes.
        munin = x86_hosts.effective(dict(self.rec(), mem_budget_mib=24576, max_tasks=6), dict(kib=32634180, cpus=8))
        saga = x86_hosts.effective(dict(self.rec(), mem_budget_mib=6144, max_tasks=2), dict(kib=16238644, cpus=6))
        self.assertEqual((munin, saga), ((24576, 6), (6144, 2)))
        for budget, kib in ((24576, 32634180), (6144, 16238644), (20480, 32 << 20)):
            self.assertLessEqual(budget + x86_hosts.HOST_FLOOR_MIB, kib >> 10)


class Admission(t86.Pool):
    """The capacity check, the cap in the role receipt and the status report."""

    def test_a_derived_host_is_ready_and_reports_its_budget(self):
        self.admit()
        self.assertEqual(x86.state()["x86-munin"][0], "ready")
        summary = x86.status()["hosts"]["x86-munin"]
        self.assertEqual((summary["mem_budget_mib"], summary["max_tasks"]), (31744 - 6348, 6))
        self.assertEqual(summary["slots"], 4)

    def test_a_controller_host_stays_held_until_its_numbers_are_set(self):
        x86_hosts.update("x86-munin", controller=True)
        self.admit()
        status, _, _, found = x86.state()["x86-munin"]
        self.assertEqual((status, found["capacity"]), ("held", False))
        x86_hosts.update("x86-munin", mem_budget=6144)
        self.admit()
        self.assertEqual(x86.state()["x86-munin"][0], "held")           # Both are needed.
        x86_hosts.update("x86-munin", max_tasks=2)
        self.admit()
        self.assertEqual(x86.state()["x86-munin"][0], "ready")
        self.assertEqual(x86.status()["hosts"]["x86-munin"]["max_tasks"], 2)

    def test_the_scratch_filesystem_must_have_been_measured(self):
        for change in (dict(scratch_kib=0), dict(scratch_total_kib=0), dict(scratch_kib=(200 << 20) + 1),
                       dict(scratch_kib="x")):
            self.admit(**change)
            with self.subTest(change=change):
                self.assertEqual(x86.state()["x86-munin"][3]["capacity"], False)
        row = t86.good_row()
        for key in ("scratch_kib", "scratch_total_kib"):
            row.pop(key)
            x86.atomic(x86.base() / "snapshots" / "x86-munin.json", json.dumps(row))
            self.assertEqual(x86.state()["x86-munin"][3]["capacity"], False)
        self.admit(scratch_kib=1, scratch_total_kib=1)
        self.assertEqual(x86.state()["x86-munin"][3]["capacity"], True)

    def test_a_slot_is_the_first_the_kernel_kills_and_gets_a_small_cpu_weight(self):
        self.assertIn("OOMScoreAdjust=500", x86.CONFINEMENT)
        self.assertIn("CPUWeight=20", x86.CONFINEMENT)
        expected = x86.gate_expected()
        self.assertEqual((expected["OOMScoreAdjust"], expected["CPUWeight"]), ("500", "20"))
        sized = x86.gate_expected(x86.confinement(dict(peak_ram_mib=1000, timeout_seconds=500)))
        self.assertEqual((sized["OOMScoreAdjust"], sized["CPUWeight"]), ("500", "20"))
        argv = x86.slot_argv("m" * 64, 0, 8, 4, "u", "g" * 64)
        self.assertIn("-pOOMScoreAdjust=500", argv)
        self.assertIn("-pCPUWeight=20", argv)

    def test_the_probe_measures_the_scratch_filesystem(self):
        import x86_probe
        stat = os.statvfs_result((4096, 4096, 1000, 400, 300, 0, 0, 0, 0, 255))
        with patch.object(x86_probe.os, "statvfs", return_value=stat) as call:
            self.assertEqual(x86_probe.scratch_space(), dict(scratch_kib=300 * 4, scratch_total_kib=1000 * 4))
        self.assertEqual(call.call_args[0][0], os.path.expanduser("~"))
        with patch.object(x86_probe.os, "statvfs", side_effect=OSError):
            self.assertEqual(x86_probe.scratch_space(), dict(scratch_kib=0, scratch_total_kib=0))

    def test_the_budget_must_leave_the_host_its_floor(self):
        total = (31 << 20) >> 10
        x86_hosts.update("x86-munin", mem_budget=total - x86_hosts.HOST_FLOOR_MIB)
        self.admit()
        self.assertEqual(x86.state()["x86-munin"][0], "ready")
        x86_hosts.update("x86-munin", mem_budget=total - x86_hosts.HOST_FLOOR_MIB + 1)
        self.admit()
        status, _, _, found = x86.state()["x86-munin"]
        self.assertEqual((status, found["capacity"]), ("held", False))

    def test_the_task_cap_fits_the_cores(self):
        x86_hosts.update("x86-munin", max_tasks=8)
        self.admit()
        self.assertEqual(x86.state()["x86-munin"][0], "ready")
        x86_hosts.update("x86-munin", max_tasks=9)      # x86.py's own rule; x86_book.pack_checks raises it.
        self.admit()
        with patch.object(x86, "checks", getattr(x86.checks, "real", x86.checks)):
            self.assertEqual(x86.state()["x86-munin"][0], "held")

    def test_a_host_with_no_budget_left_after_its_floor_is_held(self):
        self.admit(kib=4 << 20)        # 4,096 MiB less the 4,096 MiB reserve derives a budget of 0.
        status, _, _, found = x86.state()["x86-munin"]
        self.assertEqual((status, found["capacity"]), ("held", False))

    def test_a_probe_with_no_memory_reading_holds_the_host(self):
        self.admit(kib=0)
        self.assertEqual(x86.state()["x86-munin"][2]["kib"], 0)
        self.assertFalse(x86.state()["x86-munin"][3]["capacity"])

    def test_a_changed_cap_needs_the_role_applied_again(self):
        self.admit()
        self.assertEqual(x86.state()["x86-munin"][0], "ready")
        x86_hosts.update("x86-munin", max_tasks=5)
        self.assertEqual(x86.state()["x86-munin"][0], "pending")      # The receipt records cap 6.
        self.admit()
        self.assertEqual(x86.state()["x86-munin"][0], "ready")
        receipt = json.loads((x86.base() / "managed" / "x86-munin.json").read_text())
        self.assertEqual(receipt["cap"], 5)

    def test_the_installed_cap_is_the_larger_of_the_slot_cap_and_the_task_cap(self):
        row = t86.good_row()
        rec = {r["name"]: r for r in x86_hosts.records()}["x86-munin"]
        self.assertEqual(x86.cap(rec, row), 6)                         # slots 4, tasks 8 - 2.
        self.assertEqual(x86.cap(dict(rec, slots=8), row), 8)
        self.assertEqual(x86.cap(dict(rec, max_tasks=2), row), 4)
        self.assertEqual(x86.cap(dict(rec, slots=4, max_tasks=4), row), 4)

    def test_apply_installs_the_cap_and_records_it(self):
        row = t86.good_row()
        x86.activate()
        x86.atomic(x86.base() / "snapshots" / "x86-munin.json", json.dumps(row))
        seen = []
        with patch.object(x86, "play", side_effect=lambda names, folder, staged=(), caps=None:
                          seen.append(caps) or []):
            x86.apply(run=lambda *a, **k: (1, b""))
        self.assertEqual(seen, [{"x86-munin": 6}])

    def test_play_hands_the_caps_to_the_role(self):
        captured = {}

        class Proc:
            pid = 0

            def __init__(self, cmd, **kw):
                captured["cmd"] = cmd

            def wait(self, timeout=None):
                return 0
        folder = self.pool / "job"
        folder.mkdir()
        with patch.object(subprocess, "Popen", Proc):
            x86.play(["x86-munin"], folder, (), {"x86-munin": 6})
        self.assertEqual(json.loads((folder / "bundles.json").read_text())["x86_caps"], {"x86-munin": 6})


def plan_spec(ids, smoke=None):
    return dict(tasks=[dict(id=i) for i in ids], smoke=dict(task=smoke or ids[0]))


class Packing(base.X86Staged):
    """Admission: a task starts on a host only if the declared peaks of the tasks chosen for it
    plus this one fit its free budget. Memory, not a slot count, decides."""

    HOSTS = {"x86-munin": (24576, 6), "x86-gangleri": (20480, 5), "x86-saga": (6144, 2)}

    def route(self, peaks, hosts=None, timeouts=None, free=None, disk=None, scratch=None):
        route = x86_general.Route(NAME, job.approved(NAME)[0], run=lambda *a, **k: (0, b""),
                                  probe=lambda rec: {}, wait=0)
        route.limits = {t: dict(peak_ram_mib=p, timeout_seconds=(timeouts or {}).get(t, 200), scratch_mib=(scratch or {}).get(t, 0), output_mib=0)
                        for t, p in peaks.items()}
        route.info = {h: dict(budget=b, tasks=n, free=(free or {}).get(h, b), disk=(disk or {}).get(h, 1 << 30))
                      for h, (b, n) in (hosts or self.HOSTS).items()}
        return route

    def plan(self, route, ids, smoke_done=True, previous=None, accepted=None):
        spec = plan_spec(ids)
        slots = [f"{h}.{i}" for h, info in route.info.items() for i in range(info["tasks"])]
        ready = route.order(slots)
        return job.plan_wave(spec, accepted if accepted is not None else {f"x{i}" for i in range(22)},
                             collections.Counter(), previous or collections.defaultdict(set), ready,
                             smoke_done, route)

    def by_host(self, tasks):
        out = collections.defaultdict(list)
        for worker, task in tasks.items():
            out[worker.split(".")[0]].append(task)
        return {h: sorted(v) for h, v in out.items()}

    def test_the_host_with_the_most_free_budget_goes_first(self):
        route = self.route({}, free=dict(zip(self.HOSTS, (6144, 20480, 24576))))
        slots = [f"{h}.{i}" for h in self.HOSTS for i in range(2)]
        self.assertEqual([w.split(".")[0] for w in route.order(slots)],
                         ["x86-saga"] * 2 + ["x86-gangleri"] * 2 + ["x86-munin"] * 2)
        route = self.route({})
        self.assertEqual(route.order(["x86-saga.1", "x86-saga.0", "x86-gangleri.0", "x86-munin.2", "x86-munin.0"]),
                         ["x86-munin.0", "x86-munin.2", "x86-gangleri.0", "x86-saga.0", "x86-saga.1"])
        tie = self.route({}, hosts={"x86-b": (1000, 2), "x86-a": (1000, 2)})
        self.assertEqual(tie.order(["x86-b.0", "x86-a.1", "x86-a.0"]), ["x86-a.0", "x86-a.1", "x86-b.0"])
        self.assertEqual(route.order(["x86-munin.10", "x86-munin.9"]), ["x86-munin.9", "x86-munin.10"])

    def test_big_tasks_fill_a_budget_and_the_rest_go_to_the_next_host(self):
        ids = [f"t{i}" for i in range(7)]
        route = self.route({t: 8000 for t in ids})
        tasks = self.plan(route, ids)
        # 3 x 8000 = 24000 fit Munin's 24576; Gangleri's 20480 takes 2 (16000); Saga's 6144 takes none.
        self.assertEqual(self.by_host(tasks), {"x86-munin": ["t0", "t1", "t2"], "x86-gangleri": ["t3", "t4"]})

    def test_the_exact_budget_fits_and_one_mib_more_does_not(self):
        route = self.route({"a": 12288, "b": 12288, "c": 12289}, hosts={"x86-munin": (24576, 6)})
        self.assertEqual(self.by_host(self.plan(route, ["a", "b"])), {"x86-munin": ["a", "b"]})
        self.assertEqual(self.by_host(self.plan(route, ["a", "c"])), {"x86-munin": ["a"]})
        self.assertEqual(self.by_host(self.plan(route, ["c", "a", "b"])), {"x86-munin": ["c"]})

    def test_a_16_gib_task_admits_on_munin_and_gangleri_and_is_refused_by_budget_on_saga(self):
        """The v2 modem workload's 18,000 s Poor rows declare 16384 MiB: inside the 24576 MiB
        contract ceiling, so the request stands. Saga's 6144 MiB budget refuses it as a budget
        (routing, never a failed request); Munin and Gangleri take it."""
        hosts = {"x86-munin": (24576, 6), "x86-gangleri": (19456, 5), "x86-saga": (6144, 2)}
        timeouts = {"poor": 18000}
        route = self.route({"poor": 16384}, hosts=hosts, timeouts=timeouts)
        # Admission: the host's own budget decides, per host.
        self.assertEqual([route.admit(f"{h}.0", "poor", {}) for h in hosts], [True, True, False])
        # Packing: it lands on the host with the most free budget, never on Saga.
        self.assertEqual(self.by_host(self.plan(route, ["poor"])), {"x86-munin": ["poor"]})
        for gone in ({"x86-munin": (24576, 6)}, {"x86-gangleri": (19456, 5)}):
            only = {h: v for h, v in hosts.items() if h not in gone}
            self.assertEqual(list(self.by_host(self.plan(self.route({"poor": 16384}, hosts=only, timeouts=timeouts), ["poor"]))),
                             ["x86-gangleri"] if "x86-munin" in gone else ["x86-munin"])
        # Only Saga left: it waits for a bigger host and nothing is placed.
        saga = {"x86-saga": hosts["x86-saga"]}
        self.assertEqual(self.plan(self.route({"poor": 16384}, hosts=saga, timeouts=timeouts), ["poor"]), {})
        # The unit: sized 16384 + 64 MiB and 18000 + 360 s; the controller refuses a unit above the host's budget before any unit starts.
        limits = dict(peak_ram_mib=16384, timeout_seconds=18000)
        for budget in (24576, 19456):
            self.assertIn("MemoryMax=16448M", x86.confinement(limits, budget))
        with self.assertRaises(ValueError):
            x86.confinement(limits, 6144)
        # The request itself is within every host's reach: fits() is by the largest budget.
        peak = 16384
        self.assertLessEqual(peak, 24576)
        self.assertLessEqual(peak, max(b for b, _ in hosts.values()))

    def test_a_big_task_that_does_not_fit_leaves_room_for_later_small_ones(self):
        peaks = {"big1": 13312, "big2": 13312, "mid": 8000, "s1": 384, "s2": 640}
        ids = list(peaks)
        route = self.route(peaks, hosts={"x86-munin": (24576, 6), "x86-saga": (6144, 2)})
        tasks = self.plan(route, ids)
        # big1 + mid fit Munin (21312); big2 fits neither host, so it waits; the small ones go on.
        self.assertEqual(self.by_host(tasks), {"x86-munin": ["big1", "mid", "s1", "s2"]})
        self.assertNotIn("big2", tasks.values())

    def test_small_tasks_are_bound_by_the_task_cap_not_by_memory(self):
        ids = [f"t{i}" for i in range(60)]
        route = self.route({t: 448 for t in ids})
        tasks = self.plan(route, ids)
        self.assertEqual({h: len(v) for h, v in self.by_host(tasks).items()},
                         {"x86-munin": 6, "x86-gangleri": 5, "x86-saga": 2})
        self.assertLessEqual(6 * 448, 24576)     # Memory alone would have allowed far more.

    def test_a_small_budget_limits_small_tasks_too(self):
        ids = [f"t{i}" for i in range(10)]
        route = self.route({t: 448 for t in ids}, hosts={"x86-saga": (1000, 5)})
        self.assertEqual(self.by_host(self.plan(route, ids)), {"x86-saga": ["t0", "t1"]})   # 2 x 448 = 896.

    def test_free_memory_now_caps_the_budget(self):
        ids = [f"t{i}" for i in range(4)]
        route = self.route({t: 8000 for t in ids}, hosts={"x86-munin": (24576, 6)}, free={"x86-munin": 16000})
        self.assertEqual(self.by_host(self.plan(route, ids)), {"x86-munin": ["t0", "t1"]})

    def test_the_smoke_task_obeys_admission_too(self):
        route = self.route({"s": 7000, "t": 100}, hosts={"x86-saga": (6144, 2), "x86-munin": (24576, 6)},
                           free={"x86-saga": 9999999})
        # Saga would be first on free budget, but cannot hold 7000: the smoke runs on Munin.
        route.info["x86-saga"]["free"] = 6144
        tasks = self.plan(route, ["s", "t"], smoke_done=False)
        self.assertEqual(tasks, {"x86-munin.0": "s"})
        nowhere = self.route({"s": 30000}, hosts={"x86-munin": (24576, 6)})
        self.assertEqual(self.plan(nowhere, ["s"], smoke_done=False), {})

    def test_the_smoke_task_goes_to_the_host_with_the_most_free_budget(self):
        route = self.route({"s": 100, "t": 100})
        self.assertEqual(self.plan(route, ["s", "t"], smoke_done=False), {"x86-munin.0": "s"})
        previous = collections.defaultdict(set, {"s": {"x86-munin.0"}})
        self.assertEqual(self.plan(route, ["s", "t"], smoke_done=False, previous=previous), {"x86-munin.1": "s"})

    def test_scratch_space_limits_admission_like_memory(self):
        ids = [f"t{i}" for i in range(4)]
        route = self.route({t: 100 for t in ids}, hosts={"x86-munin": (24576, 6)}, scratch={t: 400 for t in ids},
                           disk={"x86-munin": 800})
        self.assertEqual(self.by_host(self.plan(route, ids)), {"x86-munin": ["t0", "t1"]})
        route = self.route({t: 100 for t in ids}, hosts={"x86-munin": (24576, 6)}, scratch={t: 400 for t in ids},
                           disk={"x86-munin": 799})
        self.assertEqual(self.by_host(self.plan(route, ids)), {"x86-munin": ["t0"]})
        route.limits["t0"]["output_mib"] = 1                 # The output allowance counts too.
        route.info["x86-munin"]["disk"] = 400
        self.assertEqual(self.plan(route, ids), {"x86-munin.0": "t1"})

    def test_a_host_with_no_disk_left_takes_nothing_and_a_roomier_one_does(self):
        route = self.route({"a": 100}, scratch={"a": 50}, disk={"x86-munin": 49, "x86-gangleri": 50})
        self.assertEqual(self.plan(route, ["a"]), {"x86-gangleri.0": "a"})

    def test_free_disk_is_the_free_space_less_a_reserve(self):
        free = x86_general.Route.free
        rec = dict(name="x86-munin", mem_budget_mib=24576, max_tasks=6)
        row = dict(available=20 << 20, kib=32 << 20, cpus=8)
        # 200 GiB filesystem: the reserve is a tenth (20 GiB). 50 GiB free leaves 30 GiB.
        self.assertEqual(free(rec, dict(row, scratch_kib=50 << 20, scratch_total_kib=200 << 20))[3], 30 * 1024)
        # 40 GiB filesystem: a tenth is 4 GiB, so the 10 GiB floor applies.
        self.assertEqual(free(rec, dict(row, scratch_kib=30 << 20, scratch_total_kib=40 << 20))[3], 20 * 1024)
        # Under the reserve: nothing, never negative.
        self.assertEqual(free(rec, dict(row, scratch_kib=5 << 20, scratch_total_kib=40 << 20))[3], 0)
        self.assertEqual(free(rec, dict(row, scratch_kib=10 << 20, scratch_total_kib=40 << 20))[3], 0)
        self.assertEqual(free(rec, dict(row, scratch_kib=(10 << 20) + 1024, scratch_total_kib=40 << 20))[3], 1)
        self.assertEqual(x86_general.DISK_RESERVE_MIB, 10240)

    def test_a_task_does_not_return_to_a_slot_it_used(self):
        ids = ["a", "b"]
        route = self.route({"a": 100, "b": 100}, hosts={"x86-munin": (24576, 6)})
        previous = collections.defaultdict(set, {"a": {"x86-munin.0"}})
        tasks = self.plan(route, ids, previous=previous)
        self.assertEqual(tasks, {"x86-munin.1": "a", "x86-munin.0": "b"})

    def test_the_longest_timeout_goes_first_and_ties_keep_manifest_order(self):
        ids = ["short", "long", "mid", "long2"]
        route = self.route({t: 100 for t in ids}, hosts={"x86-munin": (24576, 2)},
                           timeouts={"short": 100, "long": 7200, "mid": 1800, "long2": 7200})
        self.assertEqual(route.rank("long") < route.rank("mid") < route.rank("short"), True)
        tasks = self.plan(route, ids)
        self.assertEqual(sorted(tasks.values()), ["long", "long2"])
        self.assertEqual(tasks["x86-munin.0"], "long")

    def test_an_x86_request_goes_to_full_width_once_the_smoke_has_qualified(self):
        """No 1, 4, 16 ramp on x86: a young request fills every admitted slot at once."""
        ids = [f"t{i}" for i in range(10)]
        route = self.route({t: 100 for t in ids})
        full = len(self.plan(route, ids, accepted={f"x{i}" for i in range(22)}))
        self.assertGreater(full, 1)
        self.assertEqual(len(self.plan(route, ids, accepted=set())), full)
        self.assertEqual(len(self.plan(route, ids, accepted={"1", "2"})), full)
        self.assertEqual(x86_general.Route.ramp(0, 7), 7)

    def test_the_pi_path_plans_exactly_as_before(self):
        spec = plan_spec(["a", "b", "c"])
        got = job.plan_wave(spec, set(), collections.Counter(), collections.defaultdict(set),
                            ["gb-b", "gb-a"], True)
        self.assertEqual(got, {"gb-a": "a"})        # Sorted workers, a ramp of one.
        got = job.plan_wave(spec, {"p", "q", "r", "s", "t", "u"}, collections.Counter(),
                            collections.defaultdict(set), ["gb-b", "gb-a", "gb-c"], True)
        self.assertEqual(got, {"gb-a": "a", "gb-b": "b", "gb-c": "c"})

    def staged_receipt(self, route):
        x86.atomic(x86.base() / "managed" / "x86-munin.json", json.dumps(dict(bundles=[route.digest])))

    def test_ready_offers_max_tasks_slots_and_the_free_budget(self):
        route = self.route({})
        rec = dict(self.make_rec(), mem_budget_mib=24576, max_tasks=6)
        member = ("ready", rec, dict(boot="b", available=20 << 20, kib=32 << 20, cpus=8, **DISK), {})
        self.staged_receipt(route)
        with patch.object(x86, "state", return_value={"x86-munin": member}):
            slots = route.ready()
        self.assertEqual(sorted(slots), [f"x86-munin.{i}" for i in range(6)])
        # 20 GiB available less the 4 GiB host floor is 16384 MiB, under the 24576 budget.
        self.assertEqual(route.info, {"x86-munin": dict(budget=24576, tasks=6, free=16384, disk=81920, loopback=False)})
        member = ("ready", rec, dict(boot="b", available=30 << 20, kib=32 << 20, cpus=8, **DISK), {})
        with patch.object(x86, "state", return_value={"x86-munin": member}):
            route.ready()
        self.assertEqual(route.info["x86-munin"]["free"], 24576)
        member = ("ready", rec, dict(boot="b", available=3 << 20, kib=32 << 20, cpus=8, **DISK), {})
        with patch.object(x86, "state", return_value={"x86-munin": member}):
            route.ready()
        self.assertEqual(route.info["x86-munin"]["free"], 0)
        member = ("held", rec, dict(boot="b", available=30 << 20, kib=32 << 20, cpus=8, **DISK), {})
        with patch.object(x86, "state", return_value={"x86-munin": member}):
            self.assertEqual(route.ready(), {})

    def make_rec(self):
        return x86_hosts.add("x86-munin", "munin.internal", "gbx86", "/k", 4, True, key=t86.key())

    def test_a_task_above_every_budget_fails_the_request_with_a_reason(self):
        route = self.route({"ok": 24576, "huge": 24577})
        route.limits = {"ok": dict(peak_ram_mib=24576, scratch_mib=0, output_mib=0), "huge": dict(peak_ram_mib=24577, scratch_mib=0, output_mib=0)}
        route.spec = dict(tasks=[dict(id="ok"), dict(id="huge")])
        rec = dict(self.make_rec(), mem_budget_mib=24576, max_tasks=6)
        self.staged_receipt(route)
        member = ("held", rec, dict(boot="b", available=1, kib=1, cpus=1), {})
        with patch.object(x86, "state", return_value={"x86-munin": member}), \
                self.assertRaises(ValueError) as error:
            route.fits()
        self.assertIn("huge", str(error.exception))
        self.assertIn("24577", str(error.exception))
        self.assertIn("largest is 24576 MiB", str(error.exception))
        route.spec = dict(tasks=[dict(id="ok")])
        with patch.object(x86, "state", return_value={"x86-munin": member}):
            route.fits()                                          # Exactly the budget fits.
        # The budget of a disabled host does not count, nor one without the bundle.
        off = dict(rec, enabled=False)
        with patch.object(x86, "state", return_value={"x86-munin": ("disabled", off, {}, {})}), \
                self.assertRaises(ValueError):
            route.fits()
        x86.atomic(x86.base() / "managed" / "x86-munin.json", json.dumps(dict(bundles=[])))
        with patch.object(x86, "state", return_value={"x86-munin": member}), self.assertRaises(ValueError):
            route.fits()
        # A host whose budget is derived is read from its snapshot.
        self.staged_receipt(route)
        bare = dict(x86_hosts.records()[0])
        bare.pop("mem_budget_mib", None)
        bare.pop("max_tasks", None)
        route.limits["ok"] = dict(peak_ram_mib=25497, scratch_mib=0, output_mib=0)
        row = dict(boot="b", available=1, kib=32634180, cpus=8)
        with patch.object(x86, "state", return_value={"x86-munin": ("held", bare, row, {})}), \
                self.assertRaises(ValueError) as error:
            route.fits()
        self.assertIn("largest is 25496 MiB", str(error.exception))
        route.limits["ok"] = dict(peak_ram_mib=31869 - 6373, scratch_mib=0, output_mib=0)
        with patch.object(x86, "state", return_value={"x86-munin": ("held", bare, row, {})}):
            route.fits()
        # Two hosts: the larger budget decides, whichever order they come in.
        small = dict(rec, name="x86-small", mem_budget_mib=1000)
        for members in ({"x86-munin": ("held", rec, {}, {}), "x86-small": ("held", small, {}, {})},
                        {"x86-small": ("held", small, {}, {}), "x86-munin": ("held", rec, {}, {})}):
            route.limits["ok"] = dict(peak_ram_mib=24000, scratch_mib=0, output_mib=0)
            with patch.object(x86, "state", return_value=members), patch.object(
                    route, "staged_on", return_value=True):
                route.fits()


class Audit(base.X86Staged):
    """The live re-check just before dispatch."""

    def setUp(self):
        super().setUp()
        self.rec = x86_hosts.add("x86-munin", "munin.internal", "gbx86", "/k", 4, True, key=t86.key())
        x86_hosts.update("x86-munin", mem_budget=24576, max_tasks=6)
        self.rec = x86_hosts.records()[0]
        self.route = x86_general.Route(NAME, job.approved(NAME)[0], run=lambda *a, **k: (0, b""),
                                       probe=self.probe, wait=0)
        x86.atomic(x86.base() / "managed" / "x86-munin.json", json.dumps(dict(bundles=[self.route.digest])))
        self.available = 20 << 20
        self.route.limits = {f"t{i}": dict(peak_ram_mib=8000, scratch_mib=0, output_mib=0) for i in range(6)}

    def probe(self, rec):
        return dict(boot="b", available=self.available, kib=32 << 20, cpus=8, **self.disk)

    disk = DISK

    def audit(self, count):
        workers = [f"x86-munin.{i}" for i in range(count)]
        tasks = {w: f"t{i}" for i, w in enumerate(workers)}
        member = ("ready", self.rec, dict(boot="b"), {})
        with patch.object(x86, "state", return_value={"x86-munin": member}), \
                patch.object(x86, "checks", return_value={}):
            try:
                return self.route.audit(workers, tasks)
            finally:
                self.route.close()          # The x86 lock is held until the wave ends.

    def test_tasks_that_still_fit_the_live_free_memory_are_admitted(self):
        # 20 GiB free less the 4 GiB floor: 16384 MiB. Two 8000 MiB tasks fit, three do not.
        _, admitted = self.audit(2)
        self.assertEqual(admitted, {"x86-munin.0", "x86-munin.1"})
        host, row = self.route.hosts["x86-munin"]
        self.assertEqual((host["mem_budget_mib"], host["max_tasks"], row["boot"]), (24576, 6, "b"))
        self.route.hosts.clear()
        _, admitted = self.audit(3)
        self.assertEqual((admitted, self.route.hosts), (set(), {}))
        self.route.limits["t0"] = dict(peak_ram_mib=384, scratch_mib=0, output_mib=0)
        self.assertEqual(self.audit(2)[1], {"x86-munin.0", "x86-munin.1"})

    def test_exactly_the_free_memory_is_admitted(self):
        self.route.limits["t0"] = dict(peak_ram_mib=8192, scratch_mib=0, output_mib=0)
        self.route.limits["t1"] = dict(peak_ram_mib=8192, scratch_mib=0, output_mib=0)      # 16384 = 20 GiB less the 4 GiB floor.
        self.assertEqual(self.audit(2)[1], {"x86-munin.0", "x86-munin.1"})
        self.route.limits["t1"] = dict(peak_ram_mib=8193, scratch_mib=0, output_mib=0)
        self.assertEqual(self.audit(2)[1], set())

    def test_a_derived_host_is_resolved_into_the_admitted_record(self):
        x86_hosts.update("x86-munin", mem_budget="auto", max_tasks="auto")
        self.rec = x86_hosts.records()[0]
        self.assertNotIn("mem_budget_mib", self.rec)
        self.assertEqual(self.audit(2)[1], {"x86-munin.0", "x86-munin.1"})
        host, row = self.route.hosts["x86-munin"]
        self.assertEqual((host["mem_budget_mib"], host["max_tasks"]), (32768 - 6553, 6))

    def test_the_live_free_disk_limits_the_wave_too(self):
        self.route.limits = {f"t{i}": dict(peak_ram_mib=10, scratch_mib=30 * 1024, output_mib=0) for i in range(6)}
        self.disk = dict(scratch_kib=50 << 20, scratch_total_kib=200 << 20)       # 30 GiB free after its reserve.
        self.assertEqual(len(self.audit(1)[1]), 1)
        self.assertEqual(self.audit(2)[1], set())
        self.route.limits["t1"]["scratch_mib"] = 0
        self.assertEqual(len(self.audit(2)[1]), 2)
        self.disk = dict(scratch_kib=5 << 20, scratch_total_kib=200 << 20)
        self.assertEqual(self.audit(1)[1], set())
        self.disk = {}                                                           # No reading: not admitted.
        self.assertEqual(self.audit(1)[1], set())

    def test_the_output_allowance_counts_against_the_live_free_disk(self):
        self.route.limits = {f"t{i}": dict(peak_ram_mib=10, scratch_mib=0, output_mib=16 * 1024) for i in range(6)}
        self.disk = dict(scratch_kib=50 << 20, scratch_total_kib=200 << 20)       # 30 GiB free after its reserve.
        self.assertEqual(len(self.audit(1)[1]), 1)
        self.assertEqual(self.audit(2)[1], set())

    def test_the_budget_caps_the_live_free_memory(self):
        self.available = 30 << 20
        self.assertEqual(len(self.audit(3)[1]), 3)       # 24000 of 24576.
        self.route.limits["t3"] = dict(peak_ram_mib=8000, scratch_mib=0, output_mib=0)
        self.assertEqual(self.audit(4)[1], set())        # 32000 of 24576.

    def test_more_tasks_than_the_cap_are_refused(self):
        self.route.limits = {f"t{i}": dict(peak_ram_mib=10, scratch_mib=0, output_mib=0) for i in range(8)}
        x86_hosts.update("x86-munin", max_tasks=3)
        self.rec = x86_hosts.records()[0]
        self.assertEqual(len(self.audit(3)[1]), 3)
        self.assertEqual(self.audit(4)[1], set())

    def test_without_the_planned_tasks_memory_is_not_judged(self):
        member = ("ready", self.rec, dict(boot="b"), {})
        with patch.object(x86, "state", return_value={"x86-munin": member}), \
                patch.object(x86, "checks", return_value={}):
            self.assertEqual(self.route.audit(["x86-munin.0"])[1], {"x86-munin.0"})
        self.route.close()

    def test_a_rebooted_or_failing_host_is_not_admitted(self):
        member = ("ready", self.rec, dict(boot="other"), {})
        with patch.object(x86, "state", return_value={"x86-munin": member}), \
                patch.object(x86, "checks", return_value={}):
            self.assertEqual(self.route.audit(["x86-munin.0"], {"x86-munin.0": "t0"})[1], set())
        self.route.close()
        member = ("ready", self.rec, dict(boot="b"), {})
        with patch.object(x86, "state", return_value={"x86-munin": member}), \
                patch.object(x86, "checks", return_value=dict(role=False)):
            self.assertEqual(self.route.audit(["x86-munin.0"], {"x86-munin.0": "t0"})[1], set())


class Enforcement(base.X86Staged):
    """The unit, the gate and the argv carry each task's own limits."""

    def setUp(self):
        super().setUp()
        self.rec = dict(x86_hosts.add("x86-munin", "munin.internal", "gbx86", "/k", 4, True, key=t86.key()),
                        mem_budget_mib=24576, max_tasks=3)
        x86_general.extract(NAME)

    LIM = dict(peak_ram_mib=2944, scratch_mib=256, timeout_seconds=2220, output_mib=1, min_available_mib=128)

    def route(self, run, **kw):
        route = x86_general.Route(NAME, job.approved(NAME)[0], run=run, probe=lambda rec: {}, wait=0, **kw)
        route.hosts["x86-munin"] = (self.rec, {})
        return route

    def test_a_short_task_runs_attached_in_a_unit_sized_for_it(self):
        seen = []

        def run(rec, argv, timeout=60, token=None, conf=None, detach=None):
            seen.append((argv, timeout, token, conf, detach))
            return 0, b"PK"
        folder = self.root / "w"
        folder.mkdir()
        lim = dict(self.LIM, timeout_seconds=200)
        got = self.route(run).play(folder, {"x86-munin.0": dict(limits=lim)})
        self.assertEqual(got, ["x86-munin.0"])
        (argv, timeout, token, conf, detach), = seen
        self.assertEqual((timeout, detach), (x86.SLOT_TIMEOUT, None))
        self.assertEqual(conf, x86.confinement(lim, 24576))
        self.assertIn("-pMemoryMax=3008M", argv)
        self.assertIn("-pRuntimeMaxSec=240", argv)
        self.assertNotIn("-pMemoryMax=512M", argv)
        self.assertEqual(argv[argv.index("bundle") + 5], "3")        # The host's max_tasks, not its slots (4).
        self.assertIsNotNone(token)

    def test_confinement_refuses_a_task_above_the_budget_even_a_zero_one(self):
        lim = dict(peak_ram_mib=100, timeout_seconds=100)
        for budget in (0, 99):
            with self.subTest(budget=budget), self.assertRaises(ValueError):
                x86.confinement(lim, budget)
        self.assertEqual(x86.confinement(lim, 100), x86.confinement(lim))
        self.assertIs(x86.confinement(None, 0), x86.CONFINEMENT)
        self.assertEqual(x86.confinement(dict(peak_ram_mib=448, timeout_seconds=200)), x86.CONFINEMENT)

    def test_the_unit_follows_the_tasks_own_limits(self):
        for peak, seconds in ((384, 180), (13312, 21600), (24576, 43200)):
            conf = x86.confinement(dict(peak_ram_mib=peak, timeout_seconds=seconds), 24576)
            argv = x86_general.bundle_argv(base.UNIT, "g" * 64, "d" * 64, 4, dict(task="t"), conf)
            with self.subTest(peak=peak):
                self.assertIn(f"-pMemoryMax={peak + 64}M", argv)
                self.assertIn(f"-pRuntimeMaxSec={seconds + x86.runtime_margin(seconds)}", argv)
        self.assertEqual(x86_general.bundle_argv(base.UNIT, "g" * 64, "d" * 64, 4, dict(task="t")),
                         x86_general.bundle_argv(base.UNIT, "g" * 64, "d" * 64, 4, dict(task="t"), x86.CONFINEMENT))

    def test_a_task_above_the_hosts_budget_never_starts(self):
        calls = []
        folder = self.root / "w"
        folder.mkdir()
        lim = dict(self.LIM, peak_ram_mib=24577)
        got = self.route(lambda *a, **k: calls.append(a) or (0, b"PK")).play(
            folder, {"x86-munin.0": dict(limits=lim), "x86-munin.1": dict(limits=dict(lim, peak_ram_mib=24576))})
        self.assertEqual(calls and len(calls), 1)
        self.assertEqual(got, ["x86-munin.1"])
        self.assertEqual(json.loads((folder / "slot-refused").read_text()), ["x86-munin.0"])
        self.assertFalse(x86.fault_path("x86-munin").exists())     # A refusal of ours holds nothing.

    def test_the_gate_compares_the_tasks_own_limits(self):
        lim = dict(peak_ram_mib=13312, timeout_seconds=21600)
        conf = x86.confinement(lim)
        argv = gate_tests.argv()
        facts = gate_tests.clean_facts(argv)
        facts["show"].update(MemoryMax=str(13376 << 20), RuntimeMaxUSec=x86.timespan(22032))
        self.assertEqual(x86.gate_faults(facts, argv, "x86-munin", conf), [])
        self.assertEqual(x86.gate_faults(facts, argv, "x86-munin", conf, 24576), [])
        # The 512M unit that a default launch gets is a fault under the task's limits, and the task's
        # unit is a fault under the default.
        stock = gate_tests.clean_facts(argv)
        self.assertEqual(sorted(x86.gate_faults(stock, argv, "x86-munin", conf)), ["MemoryMax", "RuntimeMaxUSec"])
        self.assertEqual(sorted(x86.gate_faults(facts, argv, "x86-munin")), ["MemoryMax", "RuntimeMaxUSec"])
        for key, value in (("MemoryMax", str(13377 << 20)), ("RuntimeMaxUSec", x86.timespan(22033))):
            raised = dict(facts, show=dict(facts["show"], **{key: value}))
            with self.subTest(key=key):
                self.assertEqual(x86.gate_faults(raised, argv, "x86-munin", conf), [key])

    def test_the_gate_refuses_a_unit_above_the_hosts_budget(self):
        lim = dict(peak_ram_mib=13312, timeout_seconds=21600)
        conf = x86.confinement(lim)
        argv = gate_tests.argv()
        facts = gate_tests.clean_facts(argv)
        facts["show"].update(MemoryMax=str(13376 << 20), RuntimeMaxUSec=x86.timespan(22032))
        self.assertEqual(x86.gate_faults(facts, argv, "x86-munin", conf, 13312), [])
        self.assertEqual(x86.gate_faults(facts, argv, "x86-munin", conf, 13311), ["budget"])
        facts["show"]["MemoryMax"] = "infinity"
        self.assertIn("budget", x86.gate_faults(facts, argv, "x86-munin", conf, 24576))
        facts["show"]["MemoryMax"] = ""
        self.assertIn("budget", x86.gate_faults(facts, argv, "x86-munin", conf, 24576))
        plain = gate_tests.clean_facts(argv)
        self.assertEqual(x86.gate_faults(plain, argv, "x86-munin", x86.CONFINEMENT, 448), [])
        self.assertEqual(x86.gate_faults(plain, argv, "x86-munin", x86.CONFINEMENT, 447), ["budget"])

    def test_remote_gives_the_gate_the_units_properties_and_the_budget(self):
        conf = x86.confinement(dict(peak_ram_mib=2944, timeout_seconds=2220))
        with patch.object(x86, "gated", return_value=(0, b"")) as gate, \
                patch.object(x86, "base", return_value=Path(tempfile.gettempdir()) / "x86-large-test"), \
                patch("pathlib.Path.mkdir"):
            getattr(x86.remote, "unlocked", x86.remote)(dict(name="x86-munin"), ["a"], timeout=5, token="t", conf=conf, detach=("u", 9))  # x86.py's remote, not x86_lane's lock
        self.assertEqual(gate.call_args[0][:4], (dict(name="x86-munin"), ["a"], "t", 5))
        self.assertEqual(gate.call_args[0][5:], (conf, ("u", 9)))

    def run_gated(self, rec, conf, facts):
        with tempfile.TemporaryDirectory() as folder:
            path, seen = Path(folder, "facts"), Path(folder, "seen")
            path.write_text(json.dumps(facts) + "\n")
            with patch.object(x86.x86_hosts, "command", return_value=[sys.executable, "-c", gate_tests.FAKE_SSH]), \
                    patch.dict(os.environ, dict(GATE_FACTS=str(path), GATE_SEEN=str(seen))):
                rc, out = x86.gated(rec, gate_tests.argv(), "t" * 32, 20, Path(folder), conf)
            return rc, out, seen.read_text() if seen.exists() else None

    def test_gated_applies_the_budget_only_to_a_sized_unit(self):
        lim = dict(peak_ram_mib=13312, timeout_seconds=21600)
        conf = x86.confinement(lim)
        sized = gate_tests.clean_facts()
        sized["show"].update(MemoryMax=str(13376 << 20), RuntimeMaxUSec=x86.timespan(22032))
        rec = dict(name="x86-munin", mem_budget_mib=13312)
        self.assertEqual(self.run_gated(rec, conf, sized), (0, b"ROW after " + b"t" * 32 + b"\n", "t" * 32))
        rc, out, seen = self.run_gated(dict(rec, mem_budget_mib=13311), conf, sized)
        self.assertEqual((rc, json.loads(out), seen), (x86.GATED, ["budget"], ""))
        stock = gate_tests.clean_facts()
        self.assertEqual(self.run_gated(dict(rec, mem_budget_mib=1), None, stock)[0], 0)
        self.assertEqual(self.run_gated(rec, None, sized)[0], x86.GATED)
        self.assertEqual(self.run_gated(rec, conf, stock)[0], x86.GATED)

    def test_detach_goes_before_the_unit_in_the_gate_command(self):
        captured = []

        def popen(cmd, **kw):
            captured.append(cmd[-1])
            raise OSError("stop")
        unit = ["/usr/bin/systemd-run", "--unit=u"]
        for detach, tail in ((("unit-a", 4096), " --detach unit-a 4096 /usr/bin/systemd-run --unit=u"),
                             (None, " /usr/bin/systemd-run --unit=u")):
            captured.clear()
            with patch.object(x86_hosts, "command", return_value=["ssh"]), \
                    patch.object(subprocess, "Popen", popen), self.assertRaises(OSError):
                x86.gated(dict(name="x86-munin"), unit, "t", 5, Path("."), None, detach)
            self.assertTrue(captured[0].endswith(tail), captured[0][-120:])
            self.assertEqual("--detach unit-a" in captured[0], detach is not None)

    def test_a_maps_only_gate_refusal_gets_one_fresh_unit_then_holds(self):
        payload = b'["maps", "maps:<none>"]'
        for replies, held, units in (([(x86.GATED, payload), (0, b"PK-receipt")], False, 2),
                                     ([(x86.GATED, payload)], True, 2),
                                     ([(x86.GATED, b'["ExecStart"]')], True, 1)):
            x86.clear("x86-munin")
            seen = []

            def run(rec, argv, timeout=60, token=None, **kw):
                seen.append(next(a for a in argv if a.startswith("--unit=")))
                return replies[min(len(seen), len(replies)) - 1]
            folder = self.root / ("retry-%d-%d" % (len(replies), units))
            folder.mkdir(exist_ok=True)
            with self.subTest(replies=replies), patch("sys.stderr", io.StringIO()):
                got = self.route(run).play(folder, {"x86-munin.0": dict(limits=self.LIM)})
            self.assertEqual((len(seen), x86.fault_path("x86-munin").exists()), (units, held))
            self.assertEqual(got, [] if held else ["x86-munin.0"])
            if units == 2:
                self.assertEqual(seen[1], seen[0] + "-r")


class Script:
    """A scripted controller-to-host conversation for the detached path."""

    def __init__(self, polls, fetch=(0, b"PK-receipt"), start=None):
        self.polls, self.fetch, self.start = list(polls), fetch, start
        self.log, self.stopped = [], []

    def __call__(self, rec, argv, timeout=60, token=None, conf=None, detach=None):
        if token is not None:
            self.log.append(("start", timeout, conf, detach))
            if self.start is None:       # The gate's reply: it names the file it will fill.
                return (0, json.dumps(dict(detached=detach[0])).encode() + b"\n") if detach else (0, b"PK")
            return self.start
        if argv[:2] == ["/usr/bin/systemctl", "--user"]:
            self.stopped.append(argv[-1])
            return 0, b""
        mode = argv[5]
        self.log.append((mode, tuple(a for a in argv[6:] if a), timeout))
        if mode == "poll":
            reply = self.polls.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        return self.fetch if mode == "fetch" else (0, b"")


def state(rc=None, size=None, active=True):
    return 0, json.dumps(dict(rc=rc, size=size, active=active)).encode()


class LongBase(base.X86Staged):
    """A task over x86.ATTACHED_MAX_SECONDS: the session ends once the launcher is released and the
    controller polls. Nothing holds an SSH session for the task's run."""

    def setUp(self):
        super().setUp()
        self.rec = dict(x86_hosts.add("x86-munin", "munin.internal", "gbx86", "/k", 4, True, key=t86.key()),
                        mem_budget_mib=24576, max_tasks=4)
        x86_general.extract(NAME)
        self.now, self.slept = [0.0], []

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now[0] += seconds

    def route(self, script):
        route = x86_general.Route(NAME, job.approved(NAME)[0], run=script, probe=lambda rec: {}, wait=0,
                                  sleep=self.sleep, clock=lambda: self.now[0])
        route.hosts["x86-munin"] = (self.rec, {})
        return route

    LIMITS = dict(peak_ram_mib=2944, scratch_mib=256, timeout_seconds=1800, output_mib=1, min_available_mib=128)

    def long(self, script, limits=None):
        limits = limits or self.LIMITS
        return self.route(script).long(self.rec, "unit", ["argv"], "token", x86.confinement(limits), limits, 1 << 20)

    def play(self, script, limits, tag="wave"):
        folder = self.root / tag
        folder.mkdir(exist_ok=True)
        route = self.route(script)
        got = route.play(folder, {"x86-munin.0": dict(limits=limits)})
        return got, json.loads((folder / "slot-outcomes").read_text()), folder


class LongTasks(LongBase):
    """Detached slots: no session is held for the run."""

    def test_play_routes_by_the_attached_limit(self):
        lim = dict(self.LIMITS, timeout_seconds=200)
        script = Script([], start=(0, b"PK"))
        got, outcomes, _ = self.play(script, lim)
        self.assertEqual((got, script.log[0][0], script.log[0][1]), (["x86-munin.0"], "start", x86.SLOT_TIMEOUT))
        self.assertIsNone(script.log[0][3])
        lim = dict(self.LIMITS, timeout_seconds=201)
        script = Script([state(rc=0, size=10)])
        got, outcomes, folder = self.play(script, lim)
        self.assertEqual((got, outcomes), (["x86-munin.0"], {"x86-munin.0": "receipt"}))
        self.assertEqual(script.log[0][1], x86.DETACH_START)
        self.assertEqual((folder / "x86-munin.0.zip").read_bytes(), b"PK-receipt")

    def test_play_classifies_a_detached_slot_like_an_attached_one(self):
        lim = dict(self.LIMITS, timeout_seconds=7200)
        for rc, size, want in ((73, 0, "scratch"), (70, 0, "refused"), (2, 0, "lost"),
                               (x86.REFUSED, 0, "refused"), (x86.GATED, 0, "refused"), (0, 0, "lost")):
            x86.clear("x86-munin")
            script = Script([state(rc=rc, size=size)])
            with self.subTest(rc=rc), patch("sys.stderr", io.StringIO()):
                got, outcomes, _ = self.play(script, lim)
            self.assertEqual(outcomes, {"x86-munin.0": want})
            self.assertEqual(x86.fault_path("x86-munin").exists(), rc in (x86.REFUSED, x86.GATED))
        x86.clear("x86-munin")
        script = Script([state(rc=0, size=(2 << 20) + 5)], fetch=(0, b"x" * ((2 << 20) + 5)))
        self.assertEqual(self.play(script, lim)[1], {"x86-munin.0": "oversize"})

    def test_a_lost_detached_slot_is_never_stopped_for_lost_contact(self):
        lim = dict(self.LIMITS, timeout_seconds=7200)
        script = Script([(255, b"")] * 100)
        got, outcomes, folder = self.play(script, lim)
        self.assertEqual((got, outcomes), ([], {"x86-munin.0": "lost"}))
        self.assertEqual(script.stopped, [])
        self.assertEqual(json.loads((folder / "slot-refused").read_text()), [])
        script = Script([], start=(255, b""))                      # Never detached: the unit is stopped.
        got, outcomes, _ = self.play(script, lim)
        self.assertEqual((outcomes, len(script.stopped)), ({"x86-munin.0": "lost"}, 1))
        script = Script([state()] * 400)                           # Still running past the grace: stopped.
        got, outcomes, _ = self.play(script, lim)
        self.assertEqual((outcomes, len(script.stopped)), ({"x86-munin.0": "lost"}, 1))

    def test_a_detached_slot_is_recorded_in_the_wave_folder(self):
        lim = dict(self.LIMITS, timeout_seconds=7200)
        script = Script([state(rc=0, size=10)])
        got, outcomes, folder = self.play(script, lim)
        note = json.loads((folder / "x86-munin.0.detached").read_bytes())
        self.assertEqual((note["host"], note["slot"]), ("x86-munin", "x86-munin.0"))
        self.assertTrue(note["unit"].startswith("greybeard-x86-slot-g"))
        self.assertAlmostEqual(note["started"], time.time(), delta=60)
        short = Script([], start=(0, b"PK"))                       # An attached slot leaves none.
        got, outcomes, folder = self.play(short, dict(self.LIMITS, timeout_seconds=200), "short")
        self.assertFalse(list(folder.glob("*.detached")))
        refused = Script([], start=(x86.GATED, b'["budget"]'))     # Nor does one refused before it detached.
        got, outcomes, folder = self.play(refused, lim, "refused")
        self.assertFalse(list(folder.glob("*.detached")))
    def test_a_detached_task_polls_every_unit_it_started_on_its_own_session(self):
        lim = dict(self.LIMITS, timeout_seconds=7200)
        script = Script([state(rc=0, size=10)])
        self.play(script, lim)
        unit = next(e for e in script.log if e[0] == "poll")[1][0]
        self.assertTrue(unit.startswith("greybeard-x86-slot-g"))
        self.assertEqual(next(e for e in script.log if e[0] == "poll")[1], (unit, unit))
        self.assertEqual(next(e for e in script.log if e[0] == "start")[3][0], unit)

    def test_the_receipt_is_fetched_after_the_polls_and_the_files_removed(self):
        script = Script([state(), state(), state(rc=0, size=10)])
        self.assertEqual(self.long(script), (0, b"PK-receipt"))
        kinds = [entry[0] for entry in script.log]
        self.assertEqual(kinds, ["start", "poll", "poll", "poll", "fetch", "discard"])
        start = script.log[0]
        self.assertEqual((start[1], start[3]), (x86.DETACH_START, ("unit", (1 << 20) + 1)))
        self.assertEqual(start[2], x86.confinement(self.LIMITS))
        self.assertEqual(script.log[1][1], ("unit", "unit"))         # poll NAME UNIT
        self.assertEqual(script.log[4][1], ("unit",))                # fetch NAME
        self.assertEqual(script.stopped, [])
        self.assertEqual(self.slept, [x86.POLL_SECONDS] * 3)

    def test_the_timing_constants(self):
        self.assertEqual((x86.ATTACHED_MAX_SECONDS, x86.POLL_SECONDS, x86.LONG_POLL_SECONDS, x86.DETACH_GRACE,
                          x86.DETACH_START, x86.GONE_SECONDS, x86.CONTACT_MIN_SECONDS, x86.MARGIN_MIB,
                          x86.RUNTIME_MARGIN, x86.RELAY_FAILED, x86.UNIT_TIMEOUT),
                         (200, 30, 60, 120, 60, 120, 1800, 64, 40, 74, 75))
        self.assertEqual(x86.SLOT_RUNTIME_MAX, 240)
        self.assertEqual(x86_gate.RELAY_FAILED, x86.RELAY_FAILED)

    def test_the_runtime_margin_scales_with_the_timeout(self):
        for seconds, margin in ((1, 40), (200, 40), (1999, 40), (2000, 40), (2099, 41), (3600, 72),
                                (21600, 432), (43200, 864)):
            self.assertEqual(x86.runtime_margin(seconds), margin, seconds)
        conf = x86.confinement(dict(peak_ram_mib=448, timeout_seconds=43200))
        self.assertIn("RuntimeMaxSec=44064", conf)

    def test_the_contact_budget_is_half_an_hour_or_a_tenth_of_the_timeout(self):
        for seconds, budget in ((200, 1800), (18000, 1800), (18010, 1801), (43200, 4320)):
            self.assertEqual(x86.contact_budget(seconds), budget, seconds)
    def test_a_task_over_an_hour_polls_less_often(self):
        script = Script([state(rc=0, size=10)])
        self.long(script, dict(self.LIMITS, timeout_seconds=3600))
        self.assertEqual(self.slept, [30])
        script = Script([state(rc=0, size=10)])
        self.slept.clear()
        self.long(script, dict(self.LIMITS, timeout_seconds=3601))
        self.assertEqual(self.slept, [60])

    def test_an_empty_result_is_not_fetched(self):
        for size in (0, None):
            script = Script([state(rc=73, size=size, active=False)])
            self.assertEqual(self.long(script), (73, b""))
            self.assertEqual([e[0] for e in script.log], ["start", "poll", "discard"])

    def test_a_finished_slot_is_done_whatever_the_unit_says(self):
        script = Script([state(rc=0, size=10, active=False)])
        self.assertEqual(self.long(script)[0], 0)

    def test_the_status_is_the_launchers(self):
        for code in (0, 2, 70, 71, 73):
            script = Script([state(rc=code, size=10)])
            self.assertEqual(self.long(script), (code, b"PK-receipt"))

    def test_a_refusal_before_detaching_is_returned_as_it_came(self):
        named = json.dumps(dict(detached="unit")).encode()
        for start in ((x86.GATED, b'["MemoryMax"]'), (x86.REFUSED, b""), (255, b""), (0, b"something else"),
                      (0, b""), (1, named), (x86.GATED, named)):
            script = Script([], start=start)
            self.assertEqual(self.long(script), start)
            self.assertEqual([e[0] for e in script.log], ["start"])

    def test_the_detach_line_must_name_this_unit(self):
        script = Script([], start=(0, json.dumps(dict(detached="other")).encode()))
        self.assertEqual(self.long(script)[1], json.dumps(dict(detached="other")).encode())
        script = Script([state(rc=0, size=10)], start=(0, json.dumps(dict(detached="unit")).encode() + b"\n"))
        self.assertEqual(self.long(script)[0], 0)

    def test_a_12_hour_task_survives_a_failed_poll_for_the_contact_budget(self):
        long12 = dict(self.LIMITS, timeout_seconds=43200)          # 4,320 s of blindness, polls 60 s apart.
        bad = [(255, b""), (0, b"not json"), (0, b'{"rc": 1}'), OSError("ssh"),
               subprocess.TimeoutExpired("ssh", 40), (0, b"[]"), (0, b'{"rc":"x","size":1,"active":true}'),
               (1, state()[1]), (0, b'{"rc":true,"size":1,"active":true}')]
        for count in (11, 71):                                      # 660 s and 4,260 s: under the budget.
            script = Script((bad * 8)[:count] + [state(rc=0, size=10)])
            self.assertEqual(self.long(script, long12), (0, b"PK-receipt"), count)
        self.now[0] = 0
        script = Script([(255, b"")] * 100)
        with self.assertRaises(x86_general.Lost) as error:
            self.long(script, long12)
        self.assertIn("Lost contact", str(error.exception))
        self.assertEqual(self.now[0], 4320 + 60)                   # The poll that is 4,320 s after the first miss.
        self.assertEqual(script.stopped, [])                       # Never stops the unit.
        # A success in between restarts the count.
        self.now[0] = 0
        script = Script([(255, b"")] * 40 + [state()] + [(255, b"")] * 40 + [state(rc=0, size=10)])
        self.assertEqual(self.long(script, long12)[0], 0)

    def test_a_short_task_gives_up_after_half_an_hour_of_failed_polls(self):
        script = Script([OSError("net")] * 200)
        with self.assertRaises(x86_general.Lost):
            self.long(script)
        self.assertEqual(self.now[0], 30 + 1800)                   # The first miss at 30 s, given up 1,800 s on.
        self.assertEqual(len([e for e in script.log if e[0] == "poll"]), 1800 // 30 + 1)
    def test_a_unit_inactive_for_two_minutes_with_no_result_is_lost(self):
        gone = state(active=False)
        script = Script([gone] * 3 + [state(rc=0, size=10, active=False)])      # 90 s of silence, then the marker.
        self.assertEqual(self.long(script)[0], 0)
        script = Script([gone] * 10)
        with self.assertRaises(x86_general.Lost) as error:
            self.long(script)
        self.assertIn("without a result", str(error.exception))
        self.assertEqual(len([e for e in script.log if e[0] == "poll"]), 5)     # 30 s apart: the 5th is 120 s on.
        self.assertEqual(script.stopped, [])
        script = Script([gone, gone, state(), gone, gone, gone, state(rc=0, size=10)])    # Active again resets.
        self.assertEqual(self.long(script)[0], 0)
        script = Script([gone, gone, (255, b""), gone, gone, state(rc=0, size=10)])        # A blind poll does not.
        with self.assertRaises(x86_general.Lost):
            self.long(script)
    def test_a_unit_that_outlives_its_limit_is_lost(self):
        script = Script([state()] * 200)
        with self.assertRaises(OSError) as error:
            self.long(script)
        self.assertIn("outlived", str(error.exception))
        # RuntimeMaxSec (timeout + 40) plus the grace.
        self.assertLessEqual(self.now[0], 1800 + x86.RUNTIME_MARGIN + x86.DETACH_GRACE + x86.POLL_SECONDS)
        self.assertGreater(self.now[0], 1800 + x86.RUNTIME_MARGIN + x86.DETACH_GRACE)

    def test_a_failed_fetch_loses_the_slot(self):
        script = Script([state(rc=0, size=5)], fetch=(255, b""))
        with self.assertRaises(OSError) as error:
            self.long(script)
        self.assertIn("fetch", str(error.exception))
        self.assertNotIsInstance(error.exception, x86_general.Lost)
        self.assertNotIn("discard", [e[0] for e in script.log])

    def test_the_deadline_is_exact(self):
        lim = dict(self.LIMITS, timeout_seconds=1850)           # 1,850 + 40 + 120 = 2,010 s: 67 polls of 30 s.
        script = Script([state()] * 67 + [state(rc=0, size=10)])
        self.assertEqual(self.long(script, lim)[0], 0)
        self.now[0] = 0
        with self.assertRaises(OSError) as error:
            self.long(Script([state()] * 69 + [state(rc=0, size=10)]), lim)    # Still running at 2,040 s.
        self.assertNotIsInstance(error.exception, x86_general.Lost)
        self.assertEqual(self.now[0], 2040)

    def test_the_deadline_grows_with_the_runtime_margin(self):
        long12 = dict(self.LIMITS, timeout_seconds=43200)       # RuntimeMaxSec 44,064; the grace ends it at 44,184.
        self.assertEqual(self.long(Script([state()] * 729 + [state(rc=0, size=10)]), long12)[0], 0)   # 43,740 s.
        self.now[0] = 0
        with self.assertRaises(OSError):
            self.long(Script([state()] * 740 + [state(rc=0, size=10)]), long12)                       # 44,400 s.

    def test_the_timeout_inference_waits_for_the_whole_runtime(self):
        killed = state(rc=1, size=None, active=False)
        lim = dict(self.LIMITS, timeout_seconds=1795)           # 1,795 + 40 - 5 = 1,830 s: the 61st poll.
        self.assertEqual(self.long(Script([state()] * 59 + [killed]), lim), (1, b""))             # 1,800 s: early.
        self.now[0] = 0
        self.assertEqual(self.long(Script([state()] * 60 + [killed]), lim), (x86.UNIT_TIMEOUT, b""))
        self.now[0] = 0
        lim = dict(self.LIMITS, timeout_seconds=1790)           # 1,825 s: between the 60th and the 61st.
        self.assertEqual(self.long(Script([state()] * 59 + [killed]), lim), (1, b""))
        self.now[0] = 0
        self.assertEqual(self.long(Script([state()] * 60 + [killed]), lim), (x86.UNIT_TIMEOUT, b""))

    def test_a_failed_fetch_status_is_not_the_receipt_even_when_whole(self):
        script = Script([state(rc=0, size=10)], fetch=(255, b"PK-receipt"))
        with self.assertRaises(OSError):
            self.long(script)

    def test_a_short_or_long_fetch_is_not_the_receipt(self):
        for data in (b"PK", b"PK-receipt-and-more", b""):
            script = Script([state(rc=0, size=10)], fetch=(0, data))
            with self.subTest(data=data), self.assertRaises(OSError):
                self.long(script)
            self.assertNotIn("discard", [e[0] for e in script.log])
        self.assertEqual(self.long(Script([state(rc=0, size=10)]))[1], b"PK-receipt")

    def test_a_unit_systemd_killed_at_its_limit_is_a_timeout(self):
        # No receipt, a status that is nobody's own, and the whole RuntimeMaxSec has passed.
        self.now[0] = 0
        late = state(rc=1, size=None, active=False)
        script = Script([state()] * 61 + [late])        # The 62nd poll, at 1,860 s: over 1,800 + 40 - 5.
        self.assertEqual(self.long(script), (x86.UNIT_TIMEOUT, b""))
        for rc in (0, 2, 70, 71, 72, 73, 74, 255):       # The launcher's and gate's own: not a timeout.
            self.now[0] = 0
            script = Script([state()] * 61 + [state(rc=rc, size=None, active=False)])
            self.assertEqual(self.long(script), (rc, b""), rc)
        self.now[0] = 0                                  # Early: a plain failure, not a timeout.
        self.assertEqual(self.long(Script([state(rc=1, size=None, active=False)])), (1, b""))
        self.now[0] = 0                                  # With a receipt it is that receipt.
        script = Script([state()] * 61 + [state(rc=1, size=10, active=False)])
        self.assertEqual(self.long(script), (1, b"PK-receipt"))
    def test_no_session_is_held_for_the_run(self):
        script = Script([state()] * 3 + [state(rc=0, size=10)])
        self.long(script)
        timeouts = [e[2] if e[0] != "start" else e[1] for e in script.log]
        self.assertLessEqual(max(timeouts), 120)           # Every session is short; the task ran 1800 s.
        self.assertLess(max(timeouts), self.LIMITS["timeout_seconds"])


class Recovery(LongBase):
    """A controller that restarted mid-wave: the detached slots a dead run recorded are polled and
    their receipts fetched instead of being counted lost."""

    def setUp(self):
        super().setUp()
        self.spec = job.approved(NAME)[0]
        self.row = job.assignment("x86-munin.0", self.spec["tasks"][1], self.spec, dict(boot="b"))
        self.wave = self.root / "dead-wave"
        self.wave.mkdir()
        self.plan = {"x86-munin.0": self.row}

    def note(self, **changes):
        note = dict(host="x86-munin", unit="unit-u", slot="x86-munin.0", started=time.time())
        note.update(changes)
        (self.wave / "x86-munin.0.detached").write_text(json.dumps(note))

    def recover(self, script):
        self.route(script).recover(self.wave, self.plan)
        return [e[0] for e in script.log]

    def test_a_finished_receipt_is_fetched_and_the_files_removed(self):
        self.note()
        script = Script([state(rc=0, size=10)])
        self.assertEqual(self.recover(script), ["poll", "fetch", "discard"])
        self.assertEqual((self.wave / "x86-munin.0.zip").read_bytes(), b"PK-receipt")
        self.assertEqual(script.log[0][1], ("unit-u", "unit-u"))

    def test_a_unit_still_running_is_waited_for(self):
        self.note(started=time.time() - 100)
        script = Script([state(), state(), state(rc=0, size=10)])
        self.assertEqual(self.recover(script), ["poll"] * 3 + ["fetch", "discard"])
        self.assertTrue((self.wave / "x86-munin.0.zip").exists())

    def test_what_the_slot_said_is_classified_as_when_it_was_alive(self):
        self.note()
        self.assertEqual(self.recover(Script([state(rc=x86_general.SCRATCH_EXCEEDED, size=None)])),
                         ["poll", "discard"])
        self.assertFalse((self.wave / "x86-munin.0.zip").exists())
        self.assertFalse(x86.fault_path("x86-munin").exists())
        self.recover(Script([state(rc=x86.REFUSED, size=None)]))
        self.assertTrue(x86.fault_path("x86-munin").exists())            # A refusal holds the host.

    def test_a_unit_killed_at_its_limit_leaves_a_timeout_receipt(self):
        self.note(started=time.time() - 100)
        script = Script([state()] * 8 + [state(rc=1, size=None, active=False)])
        self.recover(script)
        with zipfile.ZipFile(self.wave / "x86-munin.0.zip") as z:
            metrics = json.loads(z.read("metrics.json"))
        self.assertEqual((metrics["failure"], metrics["reason"], metrics["task"], metrics["key"]),
                         ("ValueError", "Timeout", self.row["task"], self.row["key"]))
        with self.assertRaises(job.TimedOut):
            job.metrics(metrics, self.row, self.spec)

    def test_a_slot_that_outlived_its_limits_before_the_restart_is_not_waited_for(self):
        self.note(started=time.time() - 10000)           # Its RuntimeMaxSec and grace ended long ago.
        script = Script([state()] * 5 + [state(rc=0, size=10)])
        self.assertEqual(self.recover(script), ["poll"])
        self.assertFalse((self.wave / "x86-munin.0.zip").exists())

    def test_nothing_recoverable_leaves_the_wave_as_it_was(self):
        self.note()
        self.assertEqual(self.recover(Script([(255, b"")] * 100)), ["poll"] * 61)   # Contact never came back.
        self.assertFalse((self.wave / "x86-munin.0.zip").exists())
        (self.wave / "x86-munin.0.zip").write_bytes(b"mine")                           # Already has a receipt.
        self.assertEqual(self.recover(Script([])), [])
        self.assertEqual((self.wave / "x86-munin.0.zip").read_bytes(), b"mine")
        (self.wave / "x86-munin.0.zip").unlink()
        for bad in ("not json", json.dumps(dict(host="x86-nowhere", unit="u", started=1)),
                    json.dumps(dict(host="x86-munin")), json.dumps([])):
            (self.wave / "x86-munin.0.detached").write_text(bad)
            self.assertEqual(self.recover(Script([])), [], bad)
        self.note()
        self.plan = {}                                                                  # Not in this wave's plan.
        self.assertEqual(self.recover(Script([])), [])

    def settle(self, rc, out, limit=100):
        route = self.route(Script([]))
        rec = {r["name"]: r for r in x86_hosts.records()}["x86-munin"]
        result = route.settle(self.wave, "x86-munin.0", rec, "unit-u", rc, out, limit, self.row)
        return result, self.wave / "x86-munin.0.zip"

    def test_the_slots_end_is_classified(self):
        for rc, out, want in ((0, b"x" * 100, "receipt"), (0, b"x" * 101, "oversize"), (0, b"", "lost"),
                              (70, b"", "refused"), (2, b"", "lost"), (x86_general.SCRATCH_EXCEEDED, b"", "scratch"),
                              (x86.RELAY_FAILED, b"", "lost"), (255, b"", "lost")):
            with self.subTest(rc=rc, size=len(out)):
                self.assertEqual(self.settle(rc, out)[0], want)
        # A receipt with the timeout status is still the receipt.
        result, path = self.settle(x86.UNIT_TIMEOUT, b"PK-real")
        self.assertEqual((result, path.read_bytes()), ("receipt", b"PK-real"))
        result, path = self.settle(x86.UNIT_TIMEOUT, b"")
        self.assertEqual(result, "receipt")
        with zipfile.ZipFile(path) as z:
            metrics = json.loads(z.read("metrics.json"))
        self.assertEqual(metrics["arch"], "x86_64")
        for key in ("name", "boot", "task", "key", "argv", "bundle"):
            self.assertEqual(metrics[key], self.row.get(key), key)
        self.assertEqual(metrics["samples"], [])

    def test_a_status_255_stops_the_unit(self):
        script = Script([])
        route = self.route(script)
        rec = {r["name"]: r for r in x86_hosts.records()}["x86-munin"]
        route.settle(self.wave, "x86-munin.0", rec, "unit-u", 255, b"", 100, self.row)
        self.assertEqual(script.stopped, ["unit-u"])
        script = Script([])
        self.route(script).settle(self.wave, "x86-munin.0", rec, "unit-u", 2, b"", 100, self.row)
        self.assertEqual(script.stopped, [])

    def test_a_wave_with_no_detached_slot_is_left_alone(self):
        self.assertEqual(self.recover(Script([])), [])


class Restart(base.X86Staged):
    """general_job.submit reconciles a dead run's wave only after its detached slots were recovered."""

    def setUp(self):
        super().setUp()
        x86_hosts.add("x86-munin", "munin.internal", "gbx86", "/k", 4, True, key=t86.key())
        x86_hosts.update("x86-munin", mem_budget=24576, max_tasks=4)

    def dead_wave(self):
        """Run the smoke wave, then make it look like a dead controller's: no verdict, no receipt."""
        route = base.FakeRoute(self)
        key = spool.enqueue("policy", workload=NAME)["id"]
        with patch.object(x86_lane, "LaneRoute", return_value=route):
            spool.consume("policy", {}, None, None)
        folder = next((self.root / "jobs").iterdir())
        wave = folder / "wave-0000"
        good = (wave / "x86-munin.0.zip").read_bytes()
        for path in (wave / "checked", wave / "x86-munin.0.zip", *(folder / "accepted").glob("*.zip")):
            path.unlink()
        plan = json.loads((wave / "plan").read_bytes())
        plan["run"] = "a-dead-run"
        (wave / "plan").write_text(json.dumps(plan))
        (wave / "x86-munin.0.detached").write_text(json.dumps(
            dict(host="x86-munin", unit="unit-u", slot="x86-munin.0", started=time.time())))
        return folder, wave, good

    def restart(self, folder, script):
        now = [0.0]
        route = x86_general.Route(NAME, job.approved(NAME)[0], run=script, probe=lambda rec: {}, wait=0,
                                  sleep=lambda s: now.__setitem__(0, now[0] + s), clock=lambda: now[0])
        with patch.object(route, "staged_anywhere", return_value=False), self.assertRaises(ValueError):
            job.submit({}, None, folder.name, NAME, route=route)     # Stops after reconciling the old wave.

    def test_a_finished_receipt_survives_the_restart(self):
        folder, wave, good = self.dead_wave()
        self.restart(folder, Script([state(rc=0, size=len(good))], fetch=(0, good)))
        checked = json.loads((wave / "checked").read_bytes())
        self.assertEqual((checked["lost"], len(checked["verified"]), len(checked["accepted"])), ([], 1, 1))
        self.assertEqual(len(list((folder / "accepted").glob("*.zip"))), 1)

    def test_a_slot_that_cannot_be_recovered_is_lost_without_an_attempt(self):
        folder, wave, good = self.dead_wave()
        self.restart(folder, Script([(255, b"")] * 100))
        checked = json.loads((wave / "checked").read_bytes())
        self.assertEqual((checked["lost"], checked["verified"], checked["failed"]), (["x86-munin.0"], [], {}))


class Review(LongBase):
    """The adversarial review's proofs (F2 to F5), with the receipt sizes the fetch check requires."""
    LONG12H = dict(LongBase.LIMITS, timeout_seconds=43200)

    def test_F2_ten_failed_polls_do_not_kill_a_12h_task(self):
        script = Script([OSError("net")] * 10 + [state(rc=0, size=10)])
        self.assertEqual(self.long(script, self.LONG12H), (0, b"PK-receipt"))

    def test_F3_two_polls_in_the_gap_between_unit_exit_and_marker_do_not_lose_the_slot(self):
        script = Script([state(active=False), state(active=False), state(rc=0, size=10, active=False)])
        self.assertEqual(self.long(script, self.LONG12H), (0, b"PK-receipt"))

    def test_F4_a_short_fetch_is_not_the_receipt(self):
        script = Script([state(rc=0, size=1000)], fetch=(0, b"PK"))
        with self.assertRaises(OSError):
            self.long(script, self.LONG12H)

    def test_F5_saga_derives_no_controller_sized_budget(self):
        budget, tasks = x86_hosts.effective(dict(name="x86-saga", controller=True), dict(kib=16238644, cpus=6))
        self.assertLessEqual(budget, 6144)
        self.assertLessEqual(tasks, 2)


PROGRAM = r'''
import os, subprocess, sys
sys.path.insert(0, sys.argv[1])
os.environ["HOME"] = sys.argv[2]
import x86_gate
real = subprocess.Popen
# The slot stand-in gets exactly the stdio and close_fds the gate asks for, as the real one would.
x86_gate.subprocess.Popen = lambda argv, **kw: real(
    ["/bin/sh", "-c", "read tok; sleep 2; printf 'RECEIPT-%s' \"$tok\""], stdin=kw["stdin"],
    stdout=kw["stdout"], stderr=kw.get("stderr"), close_fds=kw.get("close_fds", True))
x86_gate.wait_running = lambda *a: None
x86_gate.facts = lambda unit, proc, python: dict(unit=unit)
x86_gate.run = lambda *a: ""
x86_gate.main(["--detach", "unit-a", "4096", "/usr/bin/systemd-run", "--unit=unit-a", "--", "x"])
'''


class DetachedGate(unittest.TestCase):
    """x86_gate's detached mode and its poll, fetch and discard sessions."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        patcher = patch.dict(os.environ, HOME=str(self.home))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.long = self.home / x86_gate.LONG

    def start(self):
        return subprocess.Popen([sys.executable, "-I", "-c", PROGRAM, str(HERE), str(self.home)],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def test_the_session_ends_while_the_slot_runs_and_the_receipt_lands_in_a_file(self):
        proc = self.start()
        facts = proc.stdout.readline()
        self.assertEqual(json.loads(facts), dict(unit="unit-a.service"))
        proc.stdin.write(b"tok\n")
        proc.stdin.close()
        began = time.monotonic()
        rest = proc.stdout.read()                   # EOF on stdout: nothing holds the session open.
        proc.wait(timeout=10)
        self.assertEqual((proc.returncode, rest), (0, json.dumps(dict(detached="unit-a")).encode() + b"\n"))
        self.assertLess(time.monotonic() - began, 1.5)          # The slot sleeps 2 s.
        self.assertFalse((self.long / "unit-a.rc").exists())
        deadline = time.monotonic() + 15
        while not (self.long / "unit-a.rc").exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual((self.long / "unit-a.out").read_bytes(), b"RECEIPT-tok")
        self.assertEqual((self.long / "unit-a.rc").read_text(), "0\n")
        self.assertEqual(sorted(p.name for p in self.long.iterdir()), ["unit-a.out", "unit-a.rc"])
        self.assertEqual(oct(self.long.stat().st_mode & 0o777), "0o700")

    def test_no_descriptor_of_the_session_outlives_it(self):
        """The slot and the relay hold none of the SSH channel: stdout, stderr and a stray
        inherited descriptor all reach EOF while the slot (2 s) still runs, or sshd never exits."""
        extra_r, extra_w = os.pipe()
        proc = subprocess.Popen([sys.executable, "-I", "-c", PROGRAM, str(HERE), str(self.home)],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                pass_fds=[extra_w])
        os.close(extra_w)
        self.addCleanup(os.close, extra_r)
        proc.stdout.readline()
        proc.stdin.write(b"tok\n")
        proc.stdin.close()
        began = time.monotonic()
        proc.stdout.read()
        proc.stderr.read()
        self.assertEqual(os.read(extra_r, 10), b"")
        self.assertLess(time.monotonic() - began, 1.0)
        proc.wait(timeout=10)
        deadline = time.monotonic() + 15
        while not (self.long / "unit-a.rc").exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual((self.long / "unit-a.out").read_bytes(), b"RECEIPT-tok")

    def test_the_detached_slot_is_started_without_the_sessions_stderr(self):
        seen = {}

        class Stop(Exception):
            pass

        def popen(argv, **kw):
            seen.update(kw)
            raise Stop
        with patch.object(x86_gate.subprocess, "Popen", popen), patch.object(x86_gate, "fork_detached",
                                                                              return_value=7), \
                self.assertRaises(Stop):
            x86_gate.main(["--detach", "unit-a", "4096", "/usr/bin/systemd-run", "--unit=unit-a", "--", "x"])
        self.assertIs(seen["stderr"], subprocess.DEVNULL)
        self.assertIs(seen["close_fds"], True)
        seen.clear()
        with patch.object(x86_gate.subprocess, "Popen", popen), self.assertRaises(Stop):
            x86_gate.main(["/usr/bin/systemd-run", "--unit=unit-a", "--", "x"])
        self.assertNotIn("stderr", seen)                         # An attached slot keeps today's.
        self.assertIs(seen["close_fds"], True)

    def test_the_forked_child_closes_what_it_inherited(self):
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        pid = os.fork()
        if not pid:
            try:
                os.dup2(r, 200)
                os.dup2(w, 3)
                os.dup2(w, 2)
                x86_gate.close_inherited({200})
                os.fstat(200)                      # Kept.
                os.fstat(2)                        # The session's own three are the caller's to replace.
                for fd in (3, w, r):
                    try:
                        os.fstat(fd)
                        os._exit(1)
                    except OSError:
                        pass
                os._exit(0)
            except BaseException:
                os._exit(2)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)
        os.close(w)

    def test_without_the_token_nothing_is_detached_and_the_gate_status_comes_back(self):
        proc = self.start()
        proc.stdout.readline()
        proc.stdin.close()
        rest = proc.stdout.read()
        proc.wait(timeout=10)
        self.assertEqual((proc.returncode, rest), (x86_gate.GATED, b""))
        self.assertFalse(self.long.exists())

    def test_bad_detach_arguments_are_refused(self):
        unit = ["/usr/bin/systemd-run", "--unit=u", "--", "x"]
        for args in (["--detach"], ["--detach", "Bad", "10"], ["--detach", "a/b", "10"], ["--detach", "a", "x"],
                     ["--detach", "a", "0"], ["--detach", "a", str(x86_gate.MAX_BYTES + 1)],
                     ["--detach", "-a", "10"], ["--detach", "a"]):
            with self.subTest(args), self.assertRaises(SystemExit) as stop:
                x86_gate.main(args + unit)
            self.assertNotEqual(stop.exception.code, 0)

    def poll(self, name="unit-a", unit="unit-a"):
        out = io.StringIO()
        with patch.object(sys, "stdout", out):
            x86_gate.main(["poll", name, unit] if unit else ["poll", name])
        return json.loads(out.getvalue())

    def test_poll_reports_the_status_size_and_the_unit(self):
        with patch.object(x86_gate, "unit_active", return_value=True) as active:
            self.assertEqual(self.poll(), dict(rc=None, size=None, active=True))
            active.assert_called_once_with("unit-a.service")
        self.long.mkdir(parents=True)
        (self.long / "unit-a.out").write_bytes(b"12345")
        (self.long / "unit-a.rc").write_text("73\n")
        with patch.object(x86_gate, "unit_active", side_effect=AssertionError("asked")):
            self.assertEqual(self.poll(), dict(rc=73, size=5, active=False))     # Done: the unit is not asked.
        (self.long / "unit-a.rc").write_text("garbage\n")
        with patch.object(x86_gate, "unit_active", return_value=False):
            self.assertEqual(self.poll(), dict(rc=None, size=5, active=False))
        self.assertEqual(self.poll(unit=""), dict(rc=None, size=5, active=False))

    def test_unit_active_reads_the_managers_word(self):
        for text, rc, want in (("active\n", 0, True), ("activating\n", 0, True), ("deactivating\n", 0, True),
                               ("reloading\n", 0, True), ("inactive\n", 3, False), ("failed\n", 3, False),
                               ("", 4, False)):
            done = subprocess.CompletedProcess([], rc, text, "")
            with self.subTest(text=text), patch.object(x86_gate.subprocess, "run", return_value=done) as run:
                self.assertEqual(x86_gate.unit_active("u.service"), want)
                self.assertEqual(run.call_args[0][0], ["/usr/bin/systemctl", "--user", "is-active", "u.service"])
        with patch.object(x86_gate.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 1)):
            self.assertTrue(x86_gate.unit_active("u.service"))    # Unknown is not gone.
        with patch.object(x86_gate.subprocess, "run", side_effect=OSError):
            self.assertTrue(x86_gate.unit_active("u.service"))

    def test_fetch_writes_the_file_and_discard_removes_both(self):
        self.long.mkdir(parents=True)
        blob = bytes(range(256)) * 600
        (self.long / "unit-a.out").write_bytes(blob)
        (self.long / "unit-a.rc").write_text("0\n")
        (self.long / "unit-a.out.part").write_bytes(b"x")
        (self.long / "unit-b.out").write_bytes(b"other")
        out = io.TextIOWrapper(io.BytesIO())
        with patch.object(sys, "stdout", out):
            x86_gate.main(["fetch", "unit-a"])
        self.assertEqual(out.buffer.getvalue(), blob)
        x86_gate.main(["discard", "unit-a"])
        self.assertEqual(sorted(p.name for p in self.long.iterdir()), ["unit-b.out"])
        x86_gate.main(["discard", "unit-a"])                       # Already gone is fine.
        with self.assertRaises(OSError):
            x86_gate.main(["fetch", "unit-a"])

    def test_the_name_is_validated(self):
        for args in (["poll"], ["poll", ""], ["poll", "../x"], ["poll", "A"], ["poll", "a/b"], ["poll", "a b"],
                     ["poll", "-a"], ["poll", "a" * 122], ["poll", "a", "B"], ["poll", "a", "u", "extra"],
                     ["fetch", "../x"], ["discard", "a/b"]):
            with self.subTest(args), self.assertRaises(SystemExit) as stop:
                x86_gate.main(args)
            self.assertNotEqual(stop.exception.code, 0)
        self.assertFalse(self.long.exists())
        with patch.object(x86_gate, "unit_active", return_value=False):
            self.poll("a" * 121, "b" * 121)

    def relay(self, proc, limit=10 ** 6, name="unit-a"):
        try:
            x86_gate.relay_to_file(proc, name, limit)
        except BaseException as error:
            return error

    def files(self):
        return sorted(p.name for p in self.long.iterdir())

    def test_the_relay_publishes_a_marker_when_it_cannot_keep_the_receipt(self):
        shell = lambda: subprocess.Popen(["/bin/sh", "-c", "head -c 300000 /dev/zero; exit 3"],
                                         stdout=subprocess.PIPE)
        with patch.object(x86_gate.os, "fsync", side_effect=OSError(28, "No space left")):
            proc = shell()
            self.relay(proc)
            self.assertEqual(proc.poll(), 3)                    # Drained: the slot was never blocked.
        self.assertEqual(self.files(), ["unit-a.rc"])
        self.assertEqual((self.long / "unit-a.rc").read_text(), "74\n")
        # A rename that fails: the same.
        real = os.rename
        calls = []

        def rename(a, b):
            calls.append(b)
            if b.endswith(".out"):
                raise OSError(5, "I/O error")
            return real(a, b)
        (self.long / "unit-a.rc").unlink()
        with patch.object(x86_gate.os, "rename", rename):
            self.relay(shell())
        self.assertEqual(self.files(), ["unit-a.rc"])
        self.assertEqual((self.long / "unit-a.rc").read_text(), "74\n")

    def test_the_relay_publishes_a_marker_when_a_write_fails(self):
        shell = subprocess.Popen(["/bin/sh", "-c", "head -c 300000 /dev/zero; exit 3"], stdout=subprocess.PIPE)
        real = open

        class Full:
            def __init__(self, fp):
                self.fp = fp

            def write(self, data):
                raise OSError(28, "No space left")

            def __getattr__(self, name):
                return getattr(self.fp, name)

        def opener(path, *a, **k):
            fp = real(path, *a, **k)
            return Full(fp) if str(path).endswith(".out.part") else fp
        with patch("builtins.open", opener):
            self.relay(shell)
        self.assertEqual(shell.poll(), 3)
        self.assertEqual((self.long / "unit-a.rc").read_text(), "74\n")
        self.assertEqual(self.files(), ["unit-a.rc"])

    def test_the_relay_publishes_a_marker_when_it_cannot_open_the_receipt(self):
        shell = subprocess.Popen(["/bin/sh", "-c", "head -c 300000 /dev/zero"], stdout=subprocess.PIPE)
        real = open

        def opener(path, *a, **k):
            if str(path).endswith(".out.part"):
                raise OSError(13, "denied")
            return real(path, *a, **k)
        with patch("builtins.open", opener):
            self.relay(shell)
        self.assertEqual(shell.poll(), 0)
        self.assertEqual((self.long / "unit-a.rc").read_text(), "74\n")
        self.assertEqual(self.files(), ["unit-a.rc"])

    def test_the_relay_publishes_a_marker_however_it_ends(self):
        class Dies:
            stdout = None

            def wait(self):
                return 0

        class Out:
            def read1(self, n):
                raise RuntimeError("relay died")
        proc = Dies()
        proc.stdout = Out()
        self.assertIsInstance(self.relay(proc), RuntimeError)
        self.assertEqual((self.long / "unit-a.rc").read_text(), "74\n")
        self.assertEqual(self.files(), ["unit-a.rc"])

    def test_a_kept_receipt_carries_the_slots_own_status(self):
        for code in (0, 2, 73, 74):                             # 74 from the slot itself still reads as 74.
            shell = subprocess.Popen(["/bin/sh", "-c", "printf R; exit %d" % code], stdout=subprocess.PIPE)
            self.relay(shell, name="u%d" % code)
            self.assertEqual((self.long / ("u%d.rc" % code)).read_text(), "%d\n" % code)
            self.assertEqual((self.long / ("u%d.out" % code)).read_bytes(), b"R")
        self.assertEqual(self.files(), sorted("u%d.%s" % (c, e) for c in (0, 2, 73, 74) for e in ("out", "rc")))

    def test_the_relay_keeps_at_most_the_limit_and_publishes_the_status_last(self):
        class Proc:
            def __init__(self):
                self.stdout = io.BytesIO(b"abcdefghij" * 100)
                self.stdout.read1 = lambda n: self.stdout.read(7)

            def wait(self):
                return 7
        self.long.mkdir(parents=True)
        old, new = self.long / "old.out", self.long / "new.out"
        old.write_bytes(b"x")
        new.write_bytes(b"x")
        stale = time.time() - x86_gate.LONG_KEEP - 10
        os.utime(old, (stale, stale))
        x86_gate.relay_to_file(Proc(), "unit-a", 25)
        self.assertEqual((self.long / "unit-a.out").read_bytes(), (b"abcdefghij" * 3)[:25])
        self.assertEqual((self.long / "unit-a.rc").read_text(), "7\n")
        self.assertEqual(sorted(p.name for p in self.long.iterdir()), ["new.out", "unit-a.out", "unit-a.rc"])
        self.assertFalse(old.exists())
        x86_gate.relay_to_file(Proc(), "unit-c", 10 ** 6)
        self.assertEqual(len((self.long / "unit-c.out").read_bytes()), 1000)
        near = self.long / "unit-d.out"
        near.write_bytes(b"x")
        recent = time.time() - x86_gate.LONG_KEEP + 3600
        os.utime(near, (recent, recent))
        x86_gate.relay_to_file(Proc(), "unit-e", 5)
        self.assertTrue(near.exists())


class Flow(base.X86Staged):
    """general_job.submit with a scripted x86 route: it plans in the route's order, audits with
    the planned tasks, dispatches only what the audit admits and fails a task no host can hold."""

    def route(self, **kw):
        outer = self

        class Ordered(base.FakeRoute):
            def order(self, workers):
                return sorted(workers, reverse=True)

            def audit(self, workers, tasks=None):
                self.calls.append(("audit", sorted(workers), dict(tasks) if tasks is not None else None))
                return {}, set(workers) if outer.admit is None else set(outer.admit)

            def fits(self):
                if outer.fit:
                    raise job.Unplaceable(outer.fit)
        return Ordered(self, slots=("x86-a.0", "x86-b.0", "x86-c.0"), **kw)

    admit = fit = None

    def request(self, route, rounds=1):
        key = spool.enqueue("policy", workload=NAME)["id"]
        with patch.object(x86_lane, "LaneRoute", return_value=route):
            for _ in range(rounds):
                spool.consume("policy", {}, lambda names: self.fail("Pi audit"), None)
        return key

    def test_the_wave_is_planned_in_the_routes_order_and_audited_with_its_tasks(self):
        route = self.route()
        self.request(route)
        audits = [c for c in route.calls if c[0] == "audit"]
        self.assertEqual(len(audits), 1)
        smoke = self.spec["smoke"]["task"]
        self.assertEqual(audits[0][1:], (["x86-c.0"], {"x86-c.0": smoke}))      # Not the sorted first.
        self.assertEqual([c for c in route.calls if c[0] == "play"], [("play", ["x86-c.0"])])

    def test_only_the_slots_the_audit_admits_are_dispatched(self):
        self.admit = set()
        route = self.route()
        key = self.request(route, 2)
        self.assertEqual([c for c in route.calls if c[0] == "play"], [])
        self.assertEqual(spool.get(key)["status"], "running")
        self.admit = {"x86-a.0"}                    # Admitted, but not the slot that was planned.
        route = self.route()
        self.request(route)
        self.assertEqual([c for c in route.calls if c[0] == "play"], [])

    def test_a_task_no_host_can_hold_fails_the_request_before_any_wave(self):
        self.fit = "Task t declares peak_ram_mib 99999, above the memory budget of every enabled x86 host"
        route = self.route()
        key = spool.enqueue("policy", workload=NAME)["id"]
        with patch.object(x86_lane, "LaneRoute", return_value=route), self.assertRaises(ValueError) as error:
            spool.consume("policy", {}, lambda names: self.fail("Pi audit"), None)
        self.assertIn("99999", str(error.exception))
        self.assertEqual((spool.get(key)["status"], spool.get(key)["failure"]), ("failed", "Unplaceable"))
        self.assertFalse([c for c in route.calls if c[0] in ("audit", "play")])
        self.assertIn(("close",), route.calls)


class Unplaceable(base.X86Staged):
    """A task no host can hold is a refusal: refused at submit when a host has the bundle, else failed."""

    def test_the_real_check_raises_the_refusal(self):
        stub = types.SimpleNamespace(spec=dict(tasks=[dict(id="t")]), limits=dict(t=dict(peak_ram_mib=99999)),
                                     staged_on=lambda name: True)
        member = ("ready", dict(enabled=True), {}, None)
        with patch.object(x86, "state", return_value={"x86-a": member}), \
                patch.object(x86, "effective", return_value=(1000, 0)):
            with self.assertRaises(job.Unplaceable):
                x86_general.Route.fits(stub)
            stub.limits = dict(t=dict(peak_ram_mib=1000))
            x86_general.Route.fits(stub)                 # exactly the budget fits

    def test_a_host_that_does_not_answer_is_waited_for_by_its_record(self):
        """2026-12-25: a cable moved, the only enabled host in reach missed one probe, and two requests failed."""
        stub = types.SimpleNamespace(spec=dict(tasks=[dict(id="t")]), limits=dict(t=dict(peak_ram_mib=512)),
                                     networks=dict(t="loopback"), staged_on=lambda name: True)
        rec = dict(name="x86-a", enabled=True, loopback=True, mem_budget_mib=24576, max_tasks=8)
        failed = dict(now=1.0, error="probe failed")

        def fits(rec, status="offline", row=failed):
            with patch.object(x86, "state", return_value={"x86-a": (status, rec, row, {})}):
                return x86_general.Route.fits(stub)
        self.assertIn("waiting for x86-a", fits(rec))
        self.assertIsNone(fits(rec, "ready", dict(boot="b", loopback=x86.expected_loopback())))
        free = {k: v for k, v in rec.items() if k != "mem_budget_mib"}
        self.assertIn("waiting for x86-a", fits(free))          # Its budget comes from a probe: unknown, not zero.
        for never in (dict(rec, enabled=False), dict(rec, loopback=False), dict(rec, mem_budget_mib=511),
                      dict(free, controller=True)):
            with self.subTest(never), self.assertRaises(job.Unplaceable):
                fits(never)
        with self.assertRaises(job.Unplaceable):                # It answered, and its loopback class is broken.
            fits(rec, "ready", dict(boot="b", loopback=dict(x86.expected_loopback(), helper=False)))

    def test_it_is_refused_at_submit_once_a_host_has_the_bundle(self):
        class Route(base.FakeRoute):
            def fits(self):
                raise job.Unplaceable("Task t declares peak_ram_mib 99999, above every host")

        with patch.object(x86_general, "Route", return_value=Route(self)):
            with self.assertRaises(job.Unplaceable):
                spool.enqueue("policy", workload=NAME)
        self.assertEqual(spool.ids(), [])

    def test_nothing_is_refused_at_submit_before_a_host_has_the_bundle(self):
        class Route(base.FakeRoute):
            def fits(self):
                raise job.Unplaceable("never asked")

        with patch.object(x86_general, "Route", return_value=Route(self, staged=False)):
            key = spool.enqueue("policy", workload=NAME)["id"]
        self.assertEqual(spool.get(key)["status"], "queued")

    def test_an_unplaceable_request_is_failed_and_its_receipts_still_count(self):
        from stow import eligible
        self.assertEqual(spool.stop_status(dict(runner="general"), "Unplaceable"), "failed")
        self.assertEqual(spool.stop_status(dict(runner="general"), "InvalidEvidence"), "failed")
        self.assertEqual(spool.stop_status(dict(runner="general"), "operator stop"), "interrupted")
        self.assertNotIn("Unplaceable", spool.REQUEUE)          # Nobody queues it again by itself.
        self.assertTrue(eligible(dict(runner="general", id="b", workload="w/x", status="failed",
                                       failure="Unplaceable"), "a", "w/x"))


class NoRetry(base.X86Staged):
    """A long task that times out is not tried again; a short one keeps its retries."""

    def setUp(self):
        super().setUp()
        spec = base.x86_shaped()
        spec["bundle"]["sha256"] = job.digest(self.bundle)
        spec["resources"].update(timeout_seconds=7200, scratch_mib=64)
        spec["tasks"][1]["resources"] = own(448, 64, self.seconds)
        for index in self.extra:
            spec["tasks"][index]["resources"] = own(448, 64, self.seconds)
        self.spec = spec
        raw = dump(spec)
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(raw)
        job.REGISTRY[NAME] = self.pin = __import__("hashlib").sha256(raw).hexdigest()
        job.stage(NAME, self.bundle)

    seconds = 7200
    extra = ()          # Indexes of more tasks given the same long limit.
    script = ()         # What each attempt of a long task does, in order: "invalid", "refused"; then it times out.

    def route(self):
        outer = self

        class Timeouts(base.FakeRoute):
            def play(self, folder, plan):
                outer.plays.append(sorted((w, r["task"]) for w, r in plan.items()))
                done, turned = [], []
                for worker, row in plan.items():
                    if row["task"] in outer.slows:
                        mode = outer.modes.pop(0) if outer.modes else "timeout"
                        if mode == "refused":
                            turned.append(worker)
                            continue
                        if mode == "invalid":
                            (folder / (worker + ".zip")).write_bytes(b"not a receipt")
                            done.append(worker)
                            continue
                        metrics = dict(name=worker, boot=row["boot"], task=row["task"], key=row["key"],
                                       argv=row["argv"], bundle=row["bundle"], arch="x86_64",
                                       failure="ValueError", reason="Timeout", samples=[])
                        with zipfile.ZipFile(folder / (worker + ".zip"), "w") as z:
                            z.writestr("metrics.json", json.dumps(metrics))
                        done.append(worker)
                    else:
                        done += base.FakeRoute.play(self, folder, {worker: row})
                (folder / "slot-refused").write_text(json.dumps(sorted(turned)))
                return sorted(done)
        return Timeouts(self, slots=tuple(f"x86-munin.{i}" for i in range(14)))

    def run_request(self):
        self.plays = []
        self.slow = self.spec["tasks"][1]["id"]
        self.slows = {self.spec["tasks"][i]["id"] for i in (1, *self.extra)}
        self.modes = list(self.script)
        key = spool.enqueue("policy", workload=NAME)["id"]
        with patch.object(x86_lane, "LaneRoute", side_effect=lambda *a, **k: self.route()):
            try:
                for _ in range(40):
                    spool.consume("policy", {}, None, None)
                    if spool.get(key)["status"] in spool.DONE:
                        break
            except ValueError as error:
                return spool.get(key), str(error)
        return spool.get(key), None

    def test_a_task_over_an_hour_that_times_out_is_set_aside_and_the_rest_runs(self):
        record, error = self.run_request()
        self.assertEqual((record["status"], record["failure"]), ("interrupted", "TaskTimeout"))
        self.assertTrue(error.startswith("task timeout: "), error)
        self.assertIn(self.slow, error)
        self.assertIn("7200 s", error)
        self.assertIn("not retried", error)
        self.assertEqual(sum(task == self.slow for play in self.plays for _, task in play), 1)
        folder = next((self.root / "jobs").iterdir())
        others = {t["id"] for t in self.spec["tasks"]} - {self.slow}
        self.assertEqual(len(list((folder / "accepted").glob("*.zip"))), len(others))   # Every other task ran.
        wave = next(w for w in sorted(folder.glob("wave-*")) if (w / "checked").exists()
                    and read_json(w / "checked")["failed"])
        self.assertEqual(next(iter(read_json(wave / "checked")["failed"].values()))[0], "TimedOut")
        self.assertTrue(any(wave.glob("x86-munin.*.zip")))                  # The receipt is kept.
        # A resource outcome, not invalid evidence: the request is interrupted and resumable, and the
        # timed-out task is not accepted, so nothing of it is stowed or can be credited.
        job_dir = wave.parent
        self.assertFalse((job_dir / "accepted" / (job.key(self.slow) + ".zip")).exists())

    def test_the_stop_names_every_timed_out_task_and_nothing_else(self):
        error = job.TaskTimeout(["a", "b"], [7200, 43200])
        self.assertEqual(error.tasks, ["a", "b"])
        self.assertIn("a, b", str(error))
        self.assertIn("7200, 43200", str(error))
        self.assertEqual(type(error).__name__, "TaskTimeout")
        self.assertTrue(issubclass(job.TaskTimeout, ValueError))

    def test_a_requeue_runs_only_the_tasks_that_timed_out(self):
        record, error = self.run_request()
        first = next((self.root / "jobs").iterdir())
        self.assertEqual(len(list((first / "accepted").glob("*.zip"))), 2)
        # A requeue is a new request folder: it holds the other tasks' receipts (stow credits them)
        # and knows nothing of the timeout, so only the task that timed out is planned.
        again = self.root / "jobs" / "again"
        (again / "accepted").mkdir(parents=True)
        for path in (first / "accepted").glob("*.zip"):
            (again / "accepted" / path.name).write_bytes(path.read_bytes())
        self.plays = []
        smoke = self.spec["smoke"]["task"]
        with self.assertRaises(job.TaskTimeout) as stop:        # It times out again; nothing else repeats.
            for _ in range(6):
                job.submit({}, None, again.name, NAME, route=self.route())
        self.assertEqual(stop.exception.tasks, [self.slow])
        ran = {task for play in self.plays for _, task in play}
        self.assertEqual(ran, {smoke, self.slow})                # The smoke task qualifies the new folder first.

    def test_a_task_that_was_accepted_is_not_stopped_by_an_old_timeout(self):
        record, error = self.run_request()
        folder = next((self.root / "jobs").iterdir())
        self.assertTrue(any(read_json(c)["failed"] for c in folder.glob("wave-*/checked")))
        first = self.spec["tasks"][2]["id"]
        (folder / "accepted" / (job.key(self.slow) + ".zip")).write_bytes(b"")
        (folder / "accepted" / (job.key(first) + ".zip")).unlink()
        job.submit({}, None, folder.name, NAME, route=self.route())        # No stop: it was accepted.

    def test_a_task_that_timed_out_after_earlier_failures_does_not_stop_the_others(self):
        # Two invalid receipts, then its timeout: three attempts used, yet the others still run.
        type(self).script = ("invalid", "invalid")
        self.addCleanup(setattr, type(self), "script", ())
        record, error = self.run_request()
        self.assertEqual(record["failure"], "TaskTimeout", error)
        folder = next((self.root / "jobs").iterdir())
        self.assertEqual(len(list((folder / "accepted").glob("*.zip"))), 2)
        self.assertEqual(sum(task == self.slow for play in self.plays for _, task in play), 3)

    def test_a_task_that_timed_out_after_many_refusals_does_not_stop_the_others(self):
        type(self).script = ("refused",) * (job.REFUSALS - 1)
        self.addCleanup(setattr, type(self), "script", ())
        record, error = self.run_request()
        self.assertEqual(record["failure"], "TaskTimeout", error)
        folder = next((self.root / "jobs").iterdir())
        self.assertEqual(len(list((folder / "accepted").glob("*.zip"))), 2)

    def test_every_task_that_timed_out_is_listed(self):
        type(self).extra = (2,)
        self.addCleanup(setattr, type(self), "extra", ())
        self.setUp()
        record, error = self.run_request()
        self.assertEqual(record["failure"], "TaskTimeout", error)
        for index in (1, 2):
            self.assertIn(self.spec["tasks"][index]["id"], error)
        folder = next((self.root / "jobs").iterdir())
        self.assertEqual(len(list((folder / "accepted").glob("*.zip"))), 1)

    def test_a_request_whose_timed_out_task_was_accepted_completes(self):
        record, error = self.run_request()
        folder = next((self.root / "jobs").iterdir())
        (folder / "accepted" / (job.key(self.slow) + ".zip")).write_bytes(b"")
        with patch.object(job, "complete", return_value="completed") as complete:
            self.assertEqual(job.submit({}, None, folder.name, NAME, route=self.route()), "completed")
        complete.assert_called_once()

    def test_a_smoke_task_that_timed_out_stops_the_request_at_once(self):
        self.spec["smoke"]["task"] = self.spec["tasks"][1]["id"]
        raw = dump(self.spec)
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(raw)
        job.REGISTRY[NAME] = __import__("hashlib").sha256(raw).hexdigest()
        record, error = self.run_request()
        self.assertEqual(record["failure"], "TaskTimeout")
        self.assertEqual({task for play in self.plays for _, task in play}, {self.slow})   # Nothing else ran.

    def test_the_limit_is_an_hour_exactly(self):
        for seconds, retried in ((3600, True), (3601, False)):
            type(self).seconds = seconds
            self.setUp()
            record, error = self.run_request()
            with self.subTest(seconds=seconds):
                # Retried: three attempts, then the task is closed failed and the request completes with it
                # (2026-12-22; before, one task's third failure ended the request InvalidEvidence).
                self.assertEqual(record["status"], "completed" if retried else "interrupted")
                self.assertEqual(record.get("failed_tasks"), 1 if retried else None, error)
                self.assertEqual(record.get("failure"), None if retried else "TaskTimeout")
        type(self).seconds = 7200

    def test_a_short_task_keeps_its_three_attempts_on_three_slots(self):
        type(self).seconds = 3600
        self.setUp()
        record, error = self.run_request()
        self.assertEqual((record["status"], record["failed_tasks"], error), ("completed", 1, None))
        self.assertIn(self.slow, spool.report(record["id"])["result"]["failed_tasks"])
        slots = [w for play in self.plays for w, task in play if task == self.slow]
        self.assertEqual((len(slots), len(set(slots))), (job.ATTEMPTS, job.ATTEMPTS))
        type(self).seconds = 7200


def read_json(path):
    return json.loads(Path(path).read_bytes())


if __name__ == "__main__":
    unittest.main()


class GateReadsEveryExpectedField(unittest.TestCase):
    """The host gate must ask systemctl for every property the controller compares; a property
    missing from x86_gate.FIELDS reads as empty and refuses every unit (found at deploy, 2026-12-21)."""

    def test_fields_cover_gate_expected(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import x86
        import x86_gate
        missing = set(x86.gate_expected()) - set(x86_gate.FIELDS)
        self.assertEqual(missing, set())
