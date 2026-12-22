"""Offline tests for x86 primaries side by side (Alex, 2026-12-22): the next primaries in priority order fill what
the ones ahead cannot use, then a soak; a large task of an earlier one is never starved by small tasks behind it;
primaries never stop each other; each fails, stops and is requeued by itself. The hosts are test_x86_lane's
simulator behind the real LaneRoute, as in test_x86_backfill."""
import contextlib
import hashlib
import io
import json
from unittest.mock import patch
import unittest

import general_job as job
import priorities
import spool
import x86_lane
import test_x86_bundle as base
from test_general_job import NAME, dump
from test_x86_backfill import Both, HOST, SOAK
from test_x86_lane import LONG, own

SECOND = "mars-suite/second"


class Two(Both):
    """Head (NAME): smoke 448, A 16,000, B `big` MiB. Second (SECOND): smoke 448 and three 4,000 MiB tasks of
    falling length. The soak (SOAK) has 4,000 MiB tasks and a completed pass. One 24 GiB host, four slots."""

    big = 22000

    def workload(self, name, tasks, peak):
        spec = base.x86_shaped(tasks=len(tasks))
        spec.update(project=name.split("/")[0], job_name=name.split("/")[1])
        spec["bundle"]["sha256"] = job.digest(self.bundle)
        spec["resources"].update(peak_ram_mib=peak, timeout_seconds=LONG, scratch_mib=64)
        for task, (mib, seconds) in zip(spec["tasks"], tasks):
            task["resources"] = own(mib, 64, seconds)
        raw = dump(spec)
        (self.root / "workloads" / name).mkdir(parents=True, exist_ok=True)
        (self.root / "workloads" / name / "job.yaml").write_bytes(raw)
        job.REGISTRY[name] = hashlib.sha256(raw).hexdigest()
        job.stage(name, self.bundle)
        return spec

    def register_primary(self):
        self.spec = self.workload(NAME, [(448, 200), (16000, 3000), (self.big, 3000)], 22000)
        self.pin = job.REGISTRY[NAME]
        self.second_spec = self.workload(SECOND, [(448, 200), (4000, 900), (4000, 800), (4000, 700)], 4000)

    def queue(self):
        return self.primary(), spool.enqueue("policy", workload=SECOND)["id"]

    def peaks(self, workload):
        return sorted(e["peak"] for e in self.units(workload).values())

    def done(self, name):
        item = spool.enqueue("policy", workload=name)["id"]
        spool.save(dict(spool.get(item), status="completed", finished=1.0))
        (spool.path(item) / "result").write_text(json.dumps(dict(manifest=job.REGISTRY[name])))

    def filled(self):
        """Head smoke, then A; the second's smoke and two 4,000 MiB tasks in the 8,576 MiB left."""
        head, second = self.queue()
        self.tick()
        self.finish(NAME)
        self.tick()
        self.finish(SECOND)
        self.tick()
        return head, second


class SideBySide(Two):
    def test_the_second_waits_queued_while_the_head_claims_the_room(self):
        head, second = self.queue()
        self.tick()                             # the head's smoke runs alone; A and B hold the host for the head
        self.assertEqual(self.tasks_of(NAME), [self.ids[0]])
        self.assertEqual(self.tasks_of(SECOND), [])
        self.assertEqual((spool.get(second)["status"], spool.get(second)["attempts"]), ("queued", 0))

    def test_the_second_fills_what_the_head_cannot_use(self):
        head, second = self.filled()
        self.assertEqual(self.peaks(NAME), [16000])
        self.assertEqual(self.peaks(SECOND), [4000, 4000])
        self.assertEqual(self.peaks(SOAK), [448])     # the 576 MiB neither can use: the soak's smoke
        self.assertEqual(spool.get(second)["status"], "running")

    def test_a_large_task_of_the_head_is_not_starved_by_small_ones_behind_it(self):
        head, second = self.filled()
        self.finish(NAME)                       # A ends: B (22,000) fits only when both lower units are gone
        started = len(self.sim.started)
        self.tick()
        self.assertEqual(len(self.sim.started), started)
        self.finish(SECOND, sorted(self.tasks_of(SECOND))[0])
        self.tick()                             # one of the two ends: its room is not refilled
        self.assertEqual(len(self.sim.started), started)
        self.assertEqual(self.tasks_of(NAME), [])
        self.finish(SECOND)
        self.tick()
        self.assertEqual(self.peaks(NAME), [22000])
        self.assertEqual(self.sim.stopped, [])      # primaries never stop each other

    def test_a_priority_change_stops_nothing_and_the_next_placement_follows_it(self):
        head, second = self.filled()
        units = dict(x86_lane.inflight())
        priorities.set_primary(self.root, SECOND, 1, "cli")
        self.tick()
        self.assertEqual(set(x86_lane.inflight()), set(units))
        self.assertEqual(self.sim.stopped, [])
        self.assertEqual([spool.get(k)["attempts"] for k in (head, second)], [1, 1])
        self.finish(SECOND, sorted(self.tasks_of(SECOND))[0])
        self.tick()                             # the freed room goes to the second, now first
        self.assertEqual(self.peaks(SECOND), [4000, 4000])
        self.finish(NAME)
        self.tick()                             # its last task is placed before the head's B
        self.assertEqual(self.peaks(NAME), [])
        self.assertEqual(spool.get(head)["status"], "running")

    def test_an_operator_stop_of_one_leaves_the_other(self):
        head, second = self.filled()
        (spool.path(second) / "stop").write_text("stop")
        started = len(self.sim.started)
        self.tick()
        self.assertEqual(spool.get(second)["status"], "running")    # draining
        self.finish(SECOND)
        self.tick()
        item = spool.get(second)
        self.assertEqual((item["status"], item["failure"]), (spool.INTERRUPTED, "operator stop"))
        self.assertEqual(spool.get(head)["status"], "running")
        self.assertEqual(self.peaks(NAME), [16000])

    def test_a_failure_of_the_head_is_raised_after_the_others_have_stepped(self):
        head, second = self.filled()
        real = x86_lane.submit

        def submit(*args, **kw):
            if kw["name"] == NAME:
                raise ValueError("boom")
            return real(*args, **kw)
        self.finish(SECOND)
        before = len(self.sim.started)
        with patch.object(x86_lane, "submit", side_effect=submit), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "boom"):
                self.tick()
        self.assertEqual(spool.get(head)["status"], spool.INTERRUPTED)
        self.assertEqual(spool.get(second)["status"], "running")
        self.assertGreater(len(self.sim.started), before)

    def test_a_pin_change_requeues_each_and_keeps_the_order(self):
        head, second = self.filled()
        priorities.set_primary(self.root, SECOND, 1, "cli")
        for ident in (head, second):
            spool.save(dict(spool.get(ident), build="something else"))
        self.tick()
        successors = [spool.get(k)["requeued_to"] for k in (second, head)]
        self.assertEqual([i["id"] for i in spool.primaries(spool.unfinished(spool.X86))], successors)

    def test_a_first_pass_second_in_line_interrupts_a_soak_but_no_primary(self):
        self.done(NAME)                         # the head is not a first pass; the second is
        self.tick()                             # no primary: the soak runs
        self.finish(SOAK)
        self.tick()
        self.assertEqual(len(self.units(SOAK)), 4)
        head = self.primary()
        self.finish(SOAK, sorted(self.tasks_of(SOAK))[0])       # one slot and 4,576+ MiB free
        self.tick()
        self.assertEqual(self.tasks_of(NAME), [self.ids[0]])    # the head's smoke takes it
        soaks, mine = set(self.units(SOAK)), set(self.units(NAME))
        second = spool.enqueue("policy", workload=SECOND)["id"]
        with contextlib.redirect_stdout(io.StringIO()):
            for _ in range(3):
                self.tick()
        self.assertFalse(mine & set(self.sim.stopped))
        self.assertEqual(spool.get(head)["status"], "running")
        self.assertLessEqual(set(self.sim.stopped), soaks)
        self.assertEqual(self.peaks(SECOND), [])        # the host is claimed by the head's A and B


class RoomForTwo(Two):
    """No task too large to share the host: the head's B is 4,000 MiB, so both primaries run at once."""

    big = 4000

    def test_a_first_pass_second_takes_soak_room(self):
        self.done(NAME)
        self.tick()
        self.finish(SOAK)
        self.tick()
        self.assertEqual(len(self.units(SOAK)), 4)              # the soak holds every slot
        second = spool.enqueue("policy", workload=SECOND)["id"]
        with contextlib.redirect_stdout(io.StringIO()):
            self.tick()                                         # queued, no slot: it still interrupts a soak unit
        self.assertEqual(len(set(self.sim.stopped)), 1)        # one unit: all the room its smoke needs
        for _ in range(3):
            self.tick()
        self.assertEqual(self.tasks_of(SECOND), [self.second_spec["tasks"][0]["id"]])
        self.assertEqual(spool.get(second)["status"], "running")

    def test_a_first_pass_behind_a_fully_placed_head_takes_only_soak_room(self):
        self.done(NAME)
        head = self.primary()
        self.tick()                                             # head smoke; the soak holds back
        self.finish(NAME)
        self.tick()                                             # A and B placed; the soak's smoke
        self.finish(SOAK)
        self.tick()                                             # the soak takes the two slots left
        self.assertEqual((self.peaks(NAME), self.peaks(SOAK)), ([4000, 16000], [4000]))
        mine, soaks = set(self.units(NAME)), set(self.units(SOAK))
        second = spool.enqueue("policy", workload=SECOND)["id"]
        with contextlib.redirect_stdout(io.StringIO()):
            for _ in range(4):
                self.tick()
        self.assertFalse(mine & set(self.sim.stopped))
        self.assertLessEqual(set(self.sim.stopped), soaks)
        self.assertEqual(self.tasks_of(SECOND), [self.second_spec["tasks"][0]["id"]])
        self.assertEqual(spool.get(head)["status"], "running")


class ClaimedHosts(Two):
    """A claim covers only the hosts its request can use: not one it dropped or never had the bundle on."""

    def want(self, **more):
        return dict(peak_ram_mib=1000, scratch_mib=10, output_mib=1, timeout_seconds=60, network="none",
                    now=True, tried=[], **more)

    def held(self, want):
        route = self.route(name=SECOND, folder="second-1", beside=[want])
        route.info = {HOST: dict(budget=24576, tasks=4, free=5000, disk=5000, loopback=False)}
        route.running = {}
        return route.holds_back(HOST)

    def test_holds_back_only_where_the_one_ahead_can_run(self):
        self.assertTrue(self.held(self.want(hosts=[HOST], avoid=[])))
        self.assertFalse(self.held(self.want(hosts=[], avoid=[])))
        self.assertFalse(self.held(self.want(hosts=[HOST], avoid=[HOST])))
        self.assertFalse(self.held(dict(self.want(hosts=[HOST]), tried=["%s.%d" % (HOST, i) for i in range(4)])))

    def test_no_soak_unit_is_chosen_on_a_host_the_claim_leaves_out(self):
        host = lambda: dict(budget=100, live=100, held=0, disk=100, loopback=False, available=100000,
                            slots=set(), units=[dict(unit="u", worker=HOST + ".0", peak=2000, disk=0, work=1,
                                                     used=2000)])
        want = dict(self.want(), min_available_mib=0)
        self.assertEqual(x86_lane.choose([dict(want, hosts=[HOST])], {HOST: host()}), [(HOST, "u")])
        self.assertEqual(x86_lane.choose([dict(want, hosts=[])], {HOST: host()}), [])


if __name__ == "__main__":
    unittest.main()
