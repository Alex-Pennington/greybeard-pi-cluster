"""Offline tests for CPU packing on the x86 lane: a task cap above the CPUs (x86_book.pack_checks), and
admission that counts the CPU a workload's tasks were measured to use (x86_lane.cpu_share, LaneRoute.admit)."""
import json
import unittest
from unittest.mock import patch

import general_job as job
import test_x86 as t86
import test_x86_lane as tl
import x86
import x86_book
import x86_general
import x86_hosts
import x86_lane

HOST = "x86-munin"
NAME = tl.NAME


class Cap(t86.Pool):
    """The capacity check with a cap above the CPUs. The host has 8."""

    def capacity(self, **change):
        self.admit(**change)
        status, _, _, found = x86.state()[HOST]
        return status, found["capacity"]

    def test_the_cap_may_be_two_tasks_a_cpu_and_no_more(self):
        for tasks, want in ((8, ("ready", True)), (9, ("ready", True)), (16, ("ready", True))):
            x86_hosts.update(HOST, max_tasks=tasks)
            with self.subTest(tasks=tasks):
                self.assertEqual(self.capacity(), want)
        x86_hosts.update(HOST, max_tasks=9)
        self.assertEqual(self.capacity(cpus=4), ("held", False))
        self.assertTrue(self.capacity(cpus=5)[1])

    def test_the_rest_of_the_check_still_holds_the_host(self):
        x86_hosts.update(HOST, max_tasks=12, mem_budget=(31 << 10) - x86_hosts.HOST_FLOOR_MIB + 1)
        self.assertEqual(self.capacity(), ("held", False))
        x86_hosts.update(HOST, mem_budget=8192)
        self.assertEqual(self.capacity(), ("ready", True))
        self.assertEqual(self.capacity(scratch_kib=0), ("held", False))

    def test_no_other_check_changes(self):
        self.admit()
        rec, row = x86.state()[HOST][1:3]
        args = (row, x86.read(x86.base() / "managed" / (HOST + ".json")), x86.read(x86.base() / "release"), row["now"])
        rec = dict(rec, max_tasks=12)
        plain, packed = x86.checks.real(rec, *args), x86.checks(rec, *args)
        self.assertEqual({k for k in plain if plain[k] != packed[k]}, {"capacity"})

    def test_wrapping_twice_changes_nothing(self):
        once = x86.checks
        x86_book.pack_checks()
        self.assertIs(x86.checks, once)

    def test_the_installed_cap_follows_the_record(self):
        x86_hosts.update(HOST, max_tasks=12)
        self.assertEqual(x86.cap(x86_hosts.records()[0], t86.good_row()), 12)

    def test_the_worker_digest_does_not_name_the_changed_files(self):
        self.assertFalse({"x86_book.py", "x86_lane.py"} & set(x86_general.WORKER_FILES))


class Share(unittest.TestCase):
    def setUp(self):
        p = patch.dict(x86_lane.SHARES, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def test_an_unknown_workload_counts_a_whole_cpu(self):
        self.assertEqual(x86_lane.cpu_share("w", "h"), 1.0)
        for _ in range(x86_lane.SHARE_MIN - 1):
            x86_lane.observe_cpu("w", "h", 1, 10)
        self.assertEqual(x86_lane.cpu_share("w", "h"), 1.0)

    def test_the_share_weighs_long_tasks_more_and_is_per_host(self):
        for cpu, wall in ((10, 10), (0, 30), (0, 30), (30, 30)):
            x86_lane.observe_cpu("w", "h", cpu, wall)
        self.assertEqual(x86_lane.cpu_share("w", "h"), 0.4)
        self.assertEqual(x86_lane.cpu_share("w", "other"), 1.0)
        self.assertEqual(x86_lane.cpu_share("other", "h"), 1.0)

    def test_a_receipts_figures_stay_within_bounds(self):
        for bad in ((None, 1), (True, 1), ("1", 1), (-1, 1), (1, 0), (float("nan"), 1), (1, float("inf"))):
            x86_lane.observe_cpu("w", "h", *bad)
        self.assertNotIn(("w", "h"), x86_lane.SHARES)
        for _ in range(9):
            x86_lane.observe_cpu("w", "h", 0, 100)
            x86_lane.observe_cpu("v", "h", 500, 100)
        self.assertEqual((x86_lane.cpu_share("w", "h"), x86_lane.cpu_share("v", "h")), (x86_lane.SHARE_FLOOR, 1.0))


class Packing(tl.Lane):
    """One host of 2 CPUs with 6 slots."""

    cap = 6

    def setUp(self):
        super().setUp()
        p = patch.dict(x86_lane.SHARES, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def row(self):
        return dict(super().row(), cpus=2)

    def share(self, value, name=NAME):
        x86_lane.SHARES[name, HOST] = [(value, 1.0)] * x86_lane.SHARE_MIN

    def test_tasks_of_an_unknown_workload_run_one_per_cpu(self):
        self.step()
        self.finish_task(0)
        self.step()
        self.assertEqual(len(self.sim.running()), 2)

    def test_tasks_that_sleep_share_the_cpus(self):
        self.step()
        self.finish_task(0)
        self.share(0.5)
        self.step()
        self.assertEqual(len(self.sim.running()), 3)

    def test_running_tasks_of_another_request_count_at_their_own_share(self):
        self.share(0.5)
        self.share(0.9, "other/job")
        folder = self.root / "jobs" / "other-1"
        for i in range(2):
            x86.atomic(x86_lane.inflight_dir() / ("u%d.json" % i), json.dumps(dict(
                unit="u%d" % i, host=HOST, worker="%s.%d" % (HOST, i), folder=str(folder), request="other-1",
                workload="other/job", peak=1, disk=1, started=0)))
        route = self.route()
        route.ready()
        self.assertFalse(route.admit(HOST + ".2", self.ids[1], {}))
        self.share(0.7, "other/job")
        route.ready()
        self.assertTrue(route.admit(HOST + ".2", self.ids[1], {}))
        self.assertFalse(route.admit(HOST + ".3", self.ids[2], {HOST + ".2": self.ids[1]}))

    def test_an_idle_host_always_takes_one(self):
        route = self.route()
        route.ready()
        route.cpus[HOST] = 0.5
        self.assertTrue(route.admit(HOST + ".0", self.ids[0], {}))
        self.assertFalse(route.admit(HOST + ".1", self.ids[1], {HOST + ".0": self.ids[0]}))

    def test_an_accepted_receipt_is_observed(self):
        self.step()
        unit = self.sim.running()[0]
        self.sim.finish(unit, out=tl.receipt(self.sim.units[unit]["row"], cpu_seconds=0.5))
        self.step()
        self.assertEqual(list(x86_lane.SHARES[NAME, HOST]), [(0.5, 2.0)])


class Preempt(unittest.TestCase):
    """A first pass that lacks only CPU ends a soak unit for it."""

    def host(self, cpu):
        unit = dict(unit="a", worker="h.0", peak=1, disk=1, work=1, used=1, cpu=1.0)
        return dict(budget=1000, live=1000, available=1000, disk=1000, held=0, slots={"h.8", "h.9"}, loopback=False,
                    units=[unit], cpu=cpu, share=1.0)

    want = dict(peak_ram_mib=1, scratch_mib=1, output_mib=1, network="none", timeout_seconds=9, now=True, tried=[],
                min_available_mib=1)

    def test_a_unit_ends_only_when_the_cpus_are_full(self):
        self.assertEqual(x86_lane.choose([self.want], dict(h=self.host(0.0))), [("h", "a")])
        self.assertEqual(x86_lane.choose([self.want], dict(h=self.host(1.0))), [])

    def test_a_placed_task_takes_its_cpu(self):
        self.assertEqual(x86_lane.choose([self.want] * 2, dict(h=self.host(1.0))), [("h", "a")])
        self.assertEqual(x86_lane.choose([self.want] * 3, dict(h=self.host(1.0))), [("h", "a")])


if __name__ == "__main__":
    unittest.main()
