"""Offline tests for x86 soak backfill (Alex, 2026-12-21): on the x86 lane a soak runs beside the head primary in
the capacity the primary's own step could not use. The primary plans first every pass; the soak never starts on a
host where one of the primary's unplaced tasks would fit but for the soak; stop, pin change, restart and admission
keep working per request. The hosts are test_x86_lane's simulator behind the real LaneRoute."""
import hashlib
import json
import time
import unittest
from unittest.mock import patch

import general_job as job
import spool
import x86
import x86_book
import x86_general
import x86_lane
import test_x86_bundle as base
from test_general_job import NAME, dump
from test_x86_lane import LONG, REAL, Lane, own

SOAK = "mars-suite/soak-small"
HOST = "x86-munin"
BUDGET = 24576


class Both(Lane):
    """A primary (NAME) and a nominated soak (SOAK) of the x86 lane on one host: budget 24 GiB, live free memory
    large enough that the budget binds. The primary is the Lane default unless a subclass shapes it."""

    cap = 4

    def soak_spec(self):
        spec = base.x86_shaped(tasks=5)
        spec.update(project="mars-suite", job_name="soak-small")
        spec["bundle"]["sha256"] = job.digest(self.bundle)
        spec["resources"].update(peak_ram_mib=4000, timeout_seconds=LONG, scratch_mib=64)
        spec["tasks"][0]["resources"] = own(448, 64, 200)
        for task, seconds in zip(spec["tasks"][1:], (3000, 600, 1200, 900)):
            task["resources"] = own(4000, 64, seconds)
        return spec

    def register(self):
        self.register_primary()
        self.register_soak()

    def register_primary(self):
        super().register()

    def register_soak(self):
        spec = self.soak_spec()
        raw = dump(spec)
        (self.root / "workloads" / SOAK).mkdir(parents=True, exist_ok=True)
        (self.root / "workloads" / SOAK / "job.yaml").write_bytes(raw)
        job.REGISTRY[SOAK] = self.soak_pin = hashlib.sha256(raw).hexdigest()
        job.stage(SOAK, self.bundle)
        self.soak_tasks = [t["id"] for t in spec["tasks"]]

    def setUp(self):
        super().setUp()
        self.available = 40 << 20
        x86_general.extract(SOAK)
        digests = {self.digest, x86_general.Route(SOAK, job.approved(SOAK)[0], wait=0).digest}
        x86.atomic(x86.base() / "managed" / (HOST + ".json"), json.dumps(dict(bundles=sorted(digests))))
        done = spool.enqueue("policy", workload=SOAK)["id"]
        spool.save(dict(spool.get(done), status="completed", finished=1.0))
        (spool.path(done) / "result").write_text(json.dumps(dict(manifest=self.soak_pin)))
        self.nominate()
        r = patch.object(x86_lane, "LaneRoute",
                         side_effect=lambda name, spec, request, **kw: self.route(name=name, folder=request, **kw))
        r.start()
        self.addCleanup(r.stop)

    def nominate(self, **top):
        (self.root / "soaks.json").write_text(json.dumps(dict(soaks=[dict(
            workload=SOAK, manifest=self.soak_pin, priority=1, issue=19, stop="until-removed")], **top)))

    def tick(self, advance=100):
        self.now[0] += advance
        spool.consume("policy", {}, None, None, lane=spool.X86)
        self.check_admission()

    def check_admission(self):
        """The invariant across both requests: declared peaks of every unit in flight plus the live bookings never
        exceed the host's budget, and the units never exceed its task cap."""
        flying = [e for e in x86_lane.inflight().values() if e["host"] == HOST]
        self.assertLessEqual(sum(e["peak"] for e in flying) + x86_book.booked(HOST), BUDGET)
        self.assertLessEqual(len(flying), self.cap)
        self.assertEqual(len({e["worker"] for e in flying}), len(flying))      # never two units on one slot

    def units(self, workload):
        return {u: e for u, e in x86_lane.inflight().items() if e["workload"] == workload}

    def tasks_of(self, workload):
        return sorted(self.sim.task_of(u) for u in self.units(workload) if u in self.sim.units)

    def finish(self, workload, task=None):
        for unit in sorted(self.units(workload)):
            if task is None or self.sim.task_of(unit) == task:
                if self.sim.units.get(unit, {}).get("rc") is None:
                    self.sim.finish(unit)

    def soaks(self):
        return [spool.get(k) for k in spool.ids() if spool.get(k).get("soak")]

    def primary(self):
        return spool.enqueue("policy", workload=NAME)["id"]

    def passed(self):
        """The primary's workload already has a completed pass, so it interrupts nothing."""
        done = spool.enqueue("policy", workload=NAME)["id"]
        spool.save(dict(spool.get(done), status="completed", finished=1.0))
        (spool.path(done) / "result").write_text(json.dumps(dict(manifest=self.pin)))


class BigPrimary(Both):
    """The primary's tasks are large (16,000 and 20,000 MiB), so a 24 GiB host holds one at a time and the rest
    of the host is capacity only the soak's 4,000 MiB tasks can use."""

    def register_primary(self):
        spec = base.x86_shaped(tasks=3)
        spec["bundle"]["sha256"] = job.digest(self.bundle)
        spec["resources"].update(peak_ram_mib=20000, timeout_seconds=LONG, scratch_mib=64)
        spec["tasks"][0]["resources"] = own(448, 64, 200)
        spec["tasks"][1]["resources"] = own(16000, 64, LONG)
        spec["tasks"][2]["resources"] = own(20000, 64, LONG)
        self.spec = spec
        raw = dump(spec)
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(raw)
        job.REGISTRY[NAME] = self.pin = hashlib.sha256(raw).hexdigest()
        job.stage(NAME, self.bundle)

    def both_running(self):
        """Primary smoke, A (16,000) launched; the soak's smoke, then its two shortest tasks backfill."""
        key = self.primary()
        self.tick()                                     # 1: the primary's smoke runs alone
        self.finish(NAME)
        self.tick()                                     # 2: A starts; B (20,000) does not fit beside it
        self.finish(SOAK)
        self.tick()                                     # 3: the soak's two shortest tasks fill what A left
        return key

    def test_the_primary_plans_first_and_the_soak_waits_while_a_primary_task_would_fit(self):
        key = self.primary()
        self.tick()
        self.assertEqual(self.tasks_of(NAME), [self.ids[0]])
        self.assertEqual(self.tasks_of(SOAK), [])       # A would fit beside the smoke: the soak holds back
        self.tick()                                     # the smoke still runs alone: still nothing for the soak
        self.assertEqual(self.tasks_of(SOAK), [])
        (soak,) = self.soaks()
        self.assertEqual((soak["status"], soak.get("paused")), ("running", False))
        self.assertEqual(spool.get(key)["status"], "running")

    def test_the_primarys_tasks_do_not_fit_and_the_soak_backfills(self):
        self.primary()
        self.tick()
        self.finish(NAME)
        self.tick()
        self.assertEqual(self.tasks_of(NAME), [self.ids[1]])               # A only: B does not fit beside it
        self.assertEqual(self.tasks_of(SOAK), [self.soak_tasks[0]])         # the soak's smoke, alone
        self.finish(SOAK)
        self.tick()
        # Shortest first (600 s, 900 s), and only what fits in the 8,576 MiB A left.
        self.assertEqual(self.tasks_of(SOAK), sorted([self.soak_tasks[2], self.soak_tasks[4]]))
        self.assertEqual(self.tasks_of(NAME), [self.ids[1]])

    def test_a_soak_never_keeps_a_primary_task_out_for_longer_than_its_own_tasks(self):
        self.passed()
        self.both_running()
        started = len(self.sim.started)
        self.finish(NAME)                               # A ends: B would fit but for the soak's 8,000 MiB
        self.tick()
        self.assertEqual(self.tasks_of(NAME), [])
        self.assertEqual(len(self.sim.started), started)    # and the soak starts nothing more there
        self.tick()
        self.assertEqual(len(self.sim.started), started)
        self.finish(SOAK)                               # the soak's running tasks end within their own limits
        self.tick()
        self.assertEqual(self.tasks_of(NAME), [self.ids[2]])        # B, first
        self.assertEqual(self.tasks_of(SOAK), [self.soak_tasks[3]])  # then the soak backfills what B left

    def test_operator_stop_of_the_soak_drains_it_and_the_primary_goes_on(self):
        key = self.both_running()
        soak = self.soaks()[-1]["id"]
        (spool.path(soak) / "stop").write_text("stop")
        started = len(self.sim.started)
        self.finish(SOAK, self.soak_tasks[2])           # room for another 4,000 MiB task, which it must not take
        self.tick()
        self.assertEqual(spool.get(soak)["status"], "running")      # draining
        self.assertEqual(len(self.sim.started), started)
        self.finish(SOAK)
        self.tick()
        item = spool.get(soak)
        self.assertEqual((item["status"], item["failure"]), (spool.INTERRUPTED, "operator stop"))
        self.assertEqual(spool.get(key)["status"], "running")
        self.assertEqual(len(self.soaks()), 1)          # the halted entry starts no new pass
        self.assertEqual(len(list((self.root / "jobs" / (soak + "-1") / "accepted").glob("*.zip"))), 3)

    def test_operator_stop_of_the_primary_drains_it_and_the_soak_takes_the_room(self):
        key = self.both_running()
        (spool.path(key) / "stop").write_text("stop")
        self.tick()
        self.assertEqual(spool.get(key)["status"], "running")       # draining A
        self.assertEqual(len(self.tasks_of(SOAK)), 2)               # the stopped primary wants nothing: no room
        self.finish(NAME)
        self.tick()
        item = spool.get(key)
        self.assertEqual((item["status"], item["failure"]), (spool.INTERRUPTED, "operator stop"))
        self.tick()                                     # the soak is the head now and fills the host
        self.assertEqual(len(self.tasks_of(SOAK)), 4)

    def test_a_pin_change_hands_the_primary_over_and_drains_the_soak(self):
        key = self.both_running()
        soak = self.soaks()[-1]["id"]
        for ident in (key, soak):
            spool.save(dict(spool.get(ident), build="something else"))
        started = len(self.sim.started)
        self.tick()
        old = spool.get(key)
        self.assertEqual((old["status"], old["failure"]), (spool.INTERRUPTED, "reviewed build changed"))
        successor = old["requeued_to"]
        self.assertEqual(spool.get(successor)["requeued_from"], key)
        self.assertEqual(spool.get(soak)["status"], "running")      # the soak drains, not requeued
        self.assertNotIn("requeued_to", spool.get(soak))
        self.assertEqual(self.sim.stopped, [])
        self.assertEqual(len(self.sim.started), started)
        self.finish(SOAK)
        self.tick()
        item = spool.get(soak)
        self.assertEqual((item["status"], item["failure"]), (spool.INTERRUPTED, "reviewed build changed"))
        self.finish(NAME)
        for _ in range(3):
            self.tick()
        passes = self.soaks()
        self.assertEqual([p["soak_pass"] for p in passes], [1, 2])  # a fresh pass beside the successor
        self.assertEqual(spool.get(successor)["status"], "running")
        self.assertIn(job.key(self.ids[1]), json.loads(
            (self.root / "jobs" / (successor + "-1") / "carried").read_text())["tasks"])  # A landed and was credited

    def test_a_restart_with_both_running_picks_both_up(self):
        key = self.both_running()
        soak = self.soaks()[-1]["id"]
        before = dict(x86_lane.inflight())
        x86_lane.MEMO.clear()
        x86_lane.FAILS.clear()
        x86_book.unreserve()                            # a new process: no memory, no reservation of its own
        self.tick()
        self.assertEqual(set(x86_lane.inflight()), set(before))     # nothing duplicated, nothing lost
        self.assertEqual(x86_book.reservations(HOST), sum(e["peak"] for e in before.values()))
        self.finish(SOAK)
        self.finish(NAME)
        self.tick()
        self.assertEqual(len(list((self.root / "jobs" / (soak + "-1") / "accepted").glob("*.zip"))), 3)
        self.assertEqual(len(list((self.root / "jobs" / (key + "-1") / "accepted").glob("*.zip"))), 2)
        self.assertEqual(self.tasks_of(NAME), [self.ids[2]])

    def test_admission_with_a_booking_never_exceeds_the_budget(self):
        self.primary()
        x86.atomic(x86.base() / "snapshots" / (HOST + ".json"), json.dumps(dict(self.row(), now=time.time())))
        x86_book.book(HOST, 6000, 3600, "an-agent")
        for _ in range(3):
            self.tick()
            for workload in (NAME, SOAK):
                self.finish(workload, self.ids[0] if workload == NAME else self.soak_tasks[0])
        self.assertEqual(self.tasks_of(NAME), [self.ids[1]])        # 16,000 + 6,000 booked
        self.assertEqual(self.tasks_of(SOAK), [])                   # 2,576 left: no 4,000 MiB task fits
        self.finish(NAME)
        for _ in range(4):
            self.tick()
            self.finish(SOAK)

    def test_with_the_knob_off_the_soak_waits_for_the_primary(self):
        self.nominate(x86_backfill=False)
        self.primary()
        for _ in range(3):
            self.tick()
            self.finish(NAME, self.ids[0])
        self.assertEqual(self.soaks(), [])
        self.assertEqual(self.tasks_of(SOAK), [])


class SmallPrimary(Both):
    """The Lane default primary (four 448 MiB tasks) on two slots: it takes every slot."""

    cap = 2

    def test_the_primary_takes_every_slot_and_the_soak_launches_nothing(self):
        key = self.primary()
        self.tick()                                     # the smoke; the other three would fit: the soak holds back
        self.finish(NAME)
        self.tick()
        self.assertEqual(len(self.tasks_of(NAME)), 2)
        self.assertEqual(self.tasks_of(SOAK), [])
        self.finish(NAME, self.ids[2])
        self.tick()
        self.assertEqual(len(self.tasks_of(NAME)), 2)               # the freed slot went to the primary
        self.assertEqual(self.tasks_of(SOAK), [])
        self.finish(NAME)
        self.tick()                                     # the primary completes this pass
        self.assertEqual(spool.get(key)["status"], "completed")
        self.assertEqual(self.tasks_of(SOAK), [])
        self.tick()                                     # and the soak goes on as the head
        self.assertEqual(self.tasks_of(SOAK), [self.soak_tasks[0]])
        self.finish(SOAK)
        self.tick()
        self.assertEqual(len(self.tasks_of(SOAK)), 2)
        self.assertEqual(self.soaks()[-1].get("paused"), False)

    def test_a_soak_already_running_is_not_paused_by_a_new_primary(self):
        self.tick()                                     # no primary: the soak is the head and starts its smoke
        soak = self.soaks()[-1]["id"]
        self.assertEqual(self.tasks_of(SOAK), [self.soak_tasks[0]])
        self.primary()
        self.tick()                                     # the primary plans first into the slot that is left
        self.assertEqual(self.tasks_of(NAME), [self.ids[0]])
        self.assertFalse(spool.get(soak)["paused"])
        self.assertNotIn("paused_at", spool.get(soak))     # it never yielded, not even for a moment
        self.assertFalse((self.root / "jobs" / (soak + "-1") / "paused").exists())


class RoomLeft(Both):
    """The Lane default primary (four 448 MiB tasks) on four slots: once it has placed all it can run, the slot
    and memory it cannot use are the soak's."""

    cap = 4

    def test_what_the_primary_placed_is_not_held_back_for_it(self):
        self.primary()
        self.tick()
        self.finish(NAME)
        self.tick()                                     # the primary's three tasks take three slots
        self.assertEqual(len(self.tasks_of(NAME)), 3)
        self.assertEqual(self.tasks_of(SOAK), [self.soak_tasks[0]])     # and the soak's smoke the fourth


class HoldsBack(Both):
    """LaneRoute.holds_back on its own: memory, scratch and the loopback class, with the soak's units given back."""

    def held(self, wants, free=1000, disk=1000, own_peak=0, own_disk=0, loopback=False):
        route = self.route(name=SOAK, folder="soak-1", beside=wants)
        route.info = {HOST: dict(budget=BUDGET, tasks=self.cap, free=free, disk=disk, loopback=loopback)}
        route.running = {HOST: dict(peak=own_peak, disk=own_disk, workers=set(), own_peak=own_peak, own_disk=own_disk)}
        return route.holds_back(HOST)

    def want(self, peak=1000, scratch=10, output=1, network="none"):
        return dict(peak_ram_mib=peak, scratch_mib=scratch, output_mib=output, timeout_seconds=60, network=network)

    def test_memory_counts_the_soaks_own_peaks_as_free(self):
        self.assertTrue(self.held([self.want(1000)], free=1000))
        self.assertFalse(self.held([self.want(1001)], free=1000))
        self.assertTrue(self.held([self.want(5000)], free=1000, own_peak=4000))
        self.assertFalse(self.held([]))

    def test_scratch_counts_the_soaks_own_scratch_as_free(self):
        self.assertFalse(self.held([self.want(scratch=999, output=2)], disk=1000))
        self.assertTrue(self.held([self.want(scratch=999, output=2)], disk=500, own_disk=600))

    def test_a_loopback_task_holds_back_only_a_loopback_host(self):
        self.assertFalse(self.held([self.want(network="loopback")]))
        self.assertTrue(self.held([self.want(network="loopback")], loopback=True))


class PiLaneUnchanged(unittest.TestCase):
    def test_only_an_x86_general_primary_takes_a_backfill(self):
        with patch.object(spool, "x86_backfill", return_value=True):
            self.assertTrue(spool.backfills(dict(runner="general", lane=spool.X86), spool.X86))
            self.assertTrue(spool.backfills(dict(runner="general", lane=spool.X86), None))
            self.assertFalse(spool.backfills(dict(runner="general", lane=spool.ARM64), spool.ARM64))
            self.assertFalse(spool.backfills(dict(runner="general", lane=spool.ARM64), None))
            self.assertFalse(spool.backfills(dict(runner="general", lane=spool.X86, soak=True), spool.X86))
            self.assertFalse(spool.backfills(dict(workload=spool.SYNTHETIC), spool.ARM64))
        with patch.object(spool, "x86_backfill", return_value=False):
            self.assertFalse(spool.backfills(dict(runner="general", lane=spool.X86), spool.X86))


if __name__ == "__main__":
    unittest.main()
