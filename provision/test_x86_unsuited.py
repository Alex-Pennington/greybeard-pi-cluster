"""Offline tests for dropping a host that cannot run a request's workload (x86_lane.judge_hosts). Two
simulated hosts, x86-munin and x86-thridi, behind the real LaneRoute."""
import hashlib
import json
import unittest
from unittest.mock import patch

import general_job as job
import spool
import test_x86 as t86
import test_x86_bundle as base
import x86
import x86_book
import x86_hosts
import x86_lane
from test_first_pass import Hosts
from test_general_job import NAME, dump
from test_x86_lane import DISK, LONG, REAL, Lane, own, receipt

MUNIN, THRIDI = "x86-munin", "x86-thridi"


class Two(Lane):
    """Munin (24 GiB) and thridi (16 GiB, so the smoke goes to munin), two slots each, eight tasks."""

    tasks, big = 8, None

    def register(self):
        spec = base.x86_shaped(tasks=self.tasks)
        spec["bundle"]["sha256"] = job.digest(self.bundle)
        spec["resources"].update(timeout_seconds=LONG, scratch_mib=64)
        if self.big:
            spec["resources"]["peak_ram_mib"] = self.big
            for task in spec["tasks"]:
                task["resources"] = own(448, 64, LONG)
            spec["tasks"][-1]["resources"] = own(self.big, 64, 600)
        self.spec = spec
        raw = dump(spec)
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(raw)
        job.REGISTRY[NAME] = self.pin = hashlib.sha256(raw).hexdigest()
        job.stage(NAME, self.bundle)

    def setUp(self):
        super().setUp()
        x86_hosts.add(THRIDI, "thridi.internal", "gbx86", "/k", 4, True, key=t86.key())
        x86_hosts.update(THRIDI, mem_budget=16384, max_tasks=self.cap)
        x86_book.set_headroom(THRIDI, 0)
        x86.atomic(x86.base() / "managed" / (THRIDI + ".json"), json.dumps(dict(bundles=[self.digest])))
        self.free = {MUNIN: 40 << 20, THRIDI: 40 << 20}
        self.sim = Hosts()

    def row(self, host=MUNIN):
        return dict(boot="b", available=self.free.get(host, 20 << 20) if hasattr(self, "free") else 20 << 20,
                    kib=64 << 20, cpus=8, **DISK,
                    lane=dict(units=[u for u in self.sim.running() if self.sim.units[u]["host"] == host]))

    def members(self, now=None):
        return {r["name"]: ("ready", r, self.row(r["name"]), {}) for r in x86_hosts.records()}

    def route(self, name=NAME, folder=None, **kw):
        return REAL(name, job.approved(name)[0], folder or self.folder, run=self.sim,
                    probe=lambda rec: self.row(rec["name"]), wait=0, sleep=lambda s: None,
                    clock=lambda: self.now[0], **kw)

    def on(self, host):
        return [u for u in self.sim.running() if self.sim.units[u]["host"] == host]

    def bad(self, unit):
        self.sim.finish(unit, out=receipt(self.sim.units[unit]["row"], exit=1))

    def root_(self):
        return self.root / "jobs" / self.folder

    def waves(self):
        return [p.parent for p in self.batches()]

    def unsuited(self):
        return x86_lane.unsuited_hosts(self.root_())

    def started_on(self, host, since=0):
        return [u for u in self.sim.started[since:] if u in self.sim.units and self.sim.units[u]["host"] == host]

    def thridi_batch(self):
        """Today's shape: the smoke passes on munin, then a batch of two goes to thridi alone."""
        self.step()
        self.assertEqual(len(self.on(MUNIN)), 1)
        self.sim.finish(self.on(MUNIN)[0])
        self.free[MUNIN] = 0
        self.step()
        self.free[MUNIN] = 40 << 20
        self.assertEqual((len(self.on(MUNIN)), len(self.on(THRIDI))), (0, 2))

    def drive(self, fail=(), steps=60):
        """Finish every running unit (the hosts in `fail` badly) until the request completes."""
        for _ in range(steps):
            for unit in self.sim.running():
                (self.bad if self.sim.units[unit]["host"] in fail else self.sim.finish)(unit)
            summary = self.step()
            if summary:
                return summary
        self.fail("The request did not complete")


class FailureWindow(Two):
    tasks = 60

    def test_two_verifier_rejections_after_55_verified_leave_more_work(self):
        self.free[THRIDI] = 0
        self.step()
        for _ in range(28):  # Smoke and 27 pairs.
            for unit in self.sim.running():
                self.sim.finish(unit)
            self.step()
        self.assertEqual(len(self.accepted()), 55)
        self.assertEqual(len(self.sim.running()), 2)
        for unit in self.sim.running():
            self.sim.finish(unit)
        with patch.object(job, "sandbox", return_value=1) as verifier:
            self.assertIsNone(self.step())
            self.assertEqual(verifier.call_count, 2)
        self.assertTrue(self.sim.running())
        self.assertEqual(self.drive()["accepted"], self.tasks)

    def test_a_broken_build_stops_early_on_two_hosts(self):
        self.step()
        self.sim.finish(self.sim.running()[0])
        with self.assertRaisesRegex(ValueError, "Whole wave failed"):
            for _ in range(20):
                self.step()
                for unit in self.sim.running():
                    self.bad(unit)
        self.assertLess(len(self.sim.started), 1 + 3 * job.FAIL_WINDOW)

    def test_a_bad_host_that_fails_fast_is_dropped_while_the_others_still_run(self):
        for host in (MUNIN, THRIDI):
            x86_hosts.update(host, max_tasks=4)
        self.step()
        self.sim.finish(self.sim.running()[0])
        self.step()
        self.assertEqual(len(self.sim.running()), job.FAIL_WINDOW)
        good = set(self.on(MUNIN))
        for _ in range(4):                          # Munin's units are long; thridi's die at once.
            for unit in self.on(THRIDI):
                self.bad(unit)
            self.assertIsNone(self.step())
        self.assertEqual(self.on(THRIDI), [])
        self.assertLessEqual(good, set(self.sim.running()))

    def test_tasks_that_can_never_pass_do_not_end_the_request_at_its_tail(self):
        self.free[THRIDI] = 0
        x86_hosts.update(MUNIN, max_tasks=4)        # a task never gets the same slot twice
        doomed = set(self.ids[-6:])
        summary = None
        for _ in range(200):
            summary = self.step()
            if summary:
                break
            for unit in self.sim.running():
                self.bad(unit) if self.sim.task_of(unit) in doomed else self.sim.finish(unit)
        self.assertEqual((summary["accepted"], set(summary["failed_tasks"])), (self.tasks - 6, doomed))


    def test_a_requeue_with_carried_results_outlives_its_known_bad_tasks(self):
        self.free[THRIDI] = 0
        x86_hosts.update(MUNIN, max_tasks=4)        # a task never gets the same slot twice
        doomed = set(self.ids[1:11])                # ten bad tasks, planned first
        summary = None
        real, limit = x86_lane.whole_failed, job.systemic
        with patch.object(x86_lane, "whole_failed", lambda w, u=(), proven=0, *known: real(w, u, proven + 62)), \
                patch.object(job, "systemic", lambda out, failed, proven=0, *known: limit(out, failed, proven + 62)):
            for _ in range(200):
                summary = self.step()
                if summary:
                    break
                for unit in self.sim.running():
                    self.bad(unit) if self.sim.task_of(unit) in doomed else self.sim.finish(unit)
        self.assertEqual(set(summary["failed_tasks"]), doomed)


    def replay(self, doomed, known):
        """A request of which the known tasks had failed in an earlier one (stow.known)."""
        self.free[THRIDI] = 0
        x86_hosts.update(MUNIN, max_tasks=4)        # a task never gets the same slot twice
        self.root_().mkdir(parents=True)
        (self.root_() / "known").write_text(json.dumps(sorted(known)))
        for _ in range(300):
            summary = self.step()
            if summary:
                return summary
            for unit in self.sim.running():
                self.bad(unit) if self.sim.task_of(unit) in doomed else self.sim.finish(unit)

    def test_tasks_that_failed_in_an_earlier_request_run_last_and_do_not_stop_this_one(self):
        known = set(self.ids[1:21])                 # first in the plan
        summary = self.replay(known, known)
        self.assertEqual(set(summary["failed_tasks"]), known)
        self.assertEqual(summary["accepted"], self.tasks - 20)
        batches = [{r["task"] for r in json.loads(p.read_bytes())["assignments"].values()} for p in self.batches()]
        first = next(i for i, tasks in enumerate(batches) if tasks & known)
        self.assertEqual(set().union(*batches[:first + 1]) - known, set(self.ids) - known)      # all the others first
        self.assertEqual(len(self.sim.tasks), self.tasks - 20 + 20 * job.ATTEMPTS)      # all their attempts

    def stopped(self, known):
        with self.assertRaises(ValueError) as raised:
            self.replay(set(self.ids[1:]), known)
        return type(raised.exception), len(self.sim.started)

    def test_new_tasks_that_all_fail_stop_a_request_that_has_known_failures(self):
        kind, started = self.stopped(set(self.ids[1:21]))
        self.assertLess(started, 1 + 3 * job.FAIL_WINDOW)
        self.assertFalse(set(self.sim.tasks) & set(self.ids[1:21]))
        self.tearDown()
        self.doCleanups()
        self.setUp()
        self.assertEqual(self.stopped(set()), (kind, started))      # as soon as without known failures


class Unsuited(Two):
    def test_two_bad_receipts_drop_the_host_and_the_request_goes_on(self):
        self.thridi_batch()
        for unit in self.on(THRIDI):
            self.bad(unit)
        self.assertIsNone(self.step())                      # Before this change: ValueError, Whole wave failed.
        self.assertEqual(list(self.unsuited()), [THRIDI])
        self.assertEqual(self.unsuited()[THRIDI]["failed"], 2)
        since = len(self.sim.started)
        summary = self.drive()
        self.assertEqual((summary["accepted"], summary["tasks"]), (8, 8))
        self.assertNotIn("failed_tasks", summary)
        self.assertEqual(self.started_on(THRIDI, since), [])
        self.assertEqual({e for e in self.sim.tasks}, set(self.ids))
        progress = json.loads((self.root_() / "progress").read_bytes())
        self.assertEqual(list(progress["unsuited"]), [THRIDI])
        for wave in self.waves():                           # The verdicts stay on disk.
            checked = json.loads((wave / "checked").read_bytes())
            if any(w.startswith(THRIDI) for w in checked["failed"]):
                self.assertEqual(len(checked["failed"]), 2)
                break
        else:
            self.fail("No evidence of the failures")

    def test_the_failures_cost_no_attempt_and_do_not_count_as_systemic(self):
        self.thridi_batch()
        for unit in self.on(THRIDI):
            self.bad(unit)
        self.step()
        attempts = x86_lane.ledger(self.waves(), {THRIDI})[0]
        charged = x86_lane.ledger(self.waves())[0]
        self.assertEqual(sum(charged.values()) - sum(attempts.values()), 2)
        outcomes = job.judged(self.waves(), x86_lane.without_unsuited({THRIDI}))
        self.assertEqual([why for _, why in outcomes if why], [])

    def test_one_failure_does_not_drop_a_host(self):
        self.thridi_batch()
        self.bad(self.on(THRIDI)[0])
        self.step()
        self.assertEqual(self.unsuited(), {})

    def test_timeouts_do_not_drop_a_host(self):
        self.thridi_batch()
        for unit in self.on(THRIDI):
            self.sim.finish(unit, rc=x86.UNIT_TIMEOUT, out=b"")
        try:
            self.step()
        except job.TaskTimeout:
            pass
        self.assertEqual(self.unsuited(), {})

    def test_a_host_with_an_accepted_receipt_is_never_dropped(self):
        self.thridi_batch()
        first, second = self.on(THRIDI)
        self.sim.finish(first)
        self.step()
        self.bad(second)
        self.step()
        self.bad(self.on(THRIDI)[0])
        self.step()
        self.assertEqual(self.unsuited(), {})

    def test_a_broken_build_on_every_host_still_stops(self):
        self.step()
        self.sim.finish(self.sim.running()[0])
        self.step()
        with self.assertRaises((ValueError, job.InvalidEvidence)):
            self.drive(fail=(MUNIN, THRIDI))
        self.assertLessEqual(len(self.unsuited()), 1)       # Only a host beside one that had a receipt.
        self.assertNotIn(MUNIN, self.unsuited())

    def test_a_broken_smoke_stops_after_trying_both_hosts(self):
        with self.assertRaises(job.InvalidEvidence):
            self.drive(fail=(MUNIN, THRIDI))
        self.assertEqual(self.unsuited(), {})
        self.assertEqual({w.split(".")[0] for f in self.waves()
                          for w in json.loads((f / "plan").read_bytes())["assignments"]}, {MUNIN, THRIDI})

    def test_a_smoke_that_fails_on_the_roomiest_host_is_retried_on_the_other(self):
        x86_hosts.update(THRIDI, mem_budget=32768)
        self.step()
        self.assertEqual(len(self.on(THRIDI)), 1)
        self.bad(self.on(THRIDI)[0])
        self.step()
        self.assertEqual(len(self.on(MUNIN)), 1)
        summary = self.drive(fail=(THRIDI,))
        self.assertEqual(summary["accepted"], 8)
        self.assertEqual(list(self.unsuited()), [THRIDI])

    def test_bad_batch_judged_before_any_good_receipt_waits_for_the_units_in_flight(self):
        self.thridi_batch()
        self.step()                                         # Munin fills its two slots beside thridi's batch.
        self.assertEqual(len(self.on(MUNIN)), 2)
        checked = self.waves()[0] / "checked"              # Take away the only receipt judged so far.
        data = json.loads(checked.read_bytes())
        data.update(verified=[], accepted=[], lost=list(json.loads((checked.parent / "plan").read_bytes())["assignments"]))
        checked.write_text(json.dumps(data))
        for unit in self.on(THRIDI):
            self.bad(unit)
        since = len(self.sim.started)
        self.assertIsNone(self.step())                      # Not ended: units are in flight.
        self.assertEqual((self.unsuited(), self.sim.started[since:]), ({}, []))
        self.sim.finish(self.on(MUNIN)[0])
        self.assertIsNone(self.step())
        self.assertEqual(list(self.unsuited()), [THRIDI])
        self.assertEqual(self.drive()["accepted"], 8)

    def test_a_restart_keeps_the_exclusion(self):
        self.thridi_batch()
        for unit in self.on(THRIDI):
            self.bad(unit)
        self.step()
        x86_lane.MEMO.clear()
        x86_lane.FAILS.clear()
        for wave in self.waves():                           # Even where the files no longer show the reason.
            checked = wave / "checked"
            if checked.exists():
                data = json.loads(checked.read_bytes())
                data["failed"] = {}
                checked.write_text(json.dumps(data))
        since = len(self.sim.started)
        self.drive()
        self.assertEqual(self.started_on(THRIDI, since), [])


class OnlyTheDroppedHostFits(Two):
    big = 24000                                             # Only thridi's budget holds the last task.

    def test_the_request_ends_with_the_reason_once_nothing_runs(self):
        x86_hosts.update(MUNIN, mem_budget=20000)
        x86_hosts.update(THRIDI, mem_budget=24576)
        self.free[THRIDI] = 0                               # The smoke goes to munin.
        self.step()
        self.sim.finish(self.sim.running()[0])
        self.free[THRIDI] = 40 << 20
        self.free[MUNIN] = 0
        self.step()
        self.free[MUNIN] = 40 << 20
        self.assertEqual(len(self.on(THRIDI)), 2)
        for unit in self.on(THRIDI):
            self.bad(unit)
        with self.assertRaisesRegex(job.Unplaceable, "needs 24000 MiB.*unsuited: x86-thridi"):
            self.drive()


class NoSlotLeft(Two):
    cap, tasks = 1, 4

    def test_a_task_that_used_the_only_slot_left_ends_the_request_after_the_others(self):
        self.step()
        self.sim.finish(self.sim.running()[0])
        self.free[THRIDI] = 0                               # One batch for each host.
        self.step()
        self.free[THRIDI] = 40 << 20
        self.step()
        unit = self.on(MUNIN)[0]
        failed = self.sim.units[unit]["row"]["task"]
        self.bad(unit)                                      # One honest failure on munin's one slot name.
        self.step()
        with self.assertRaisesRegex(job.Unplaceable, "no unused slot left; unsuited: x86-thridi") as raised:
            self.drive(fail=(THRIDI,))
        self.assertIn(failed, str(raised.exception))
        self.assertEqual(len(self.accepted()), 3)


class Silent(Two):
    """Every host misses a probe for a while, as when the controller's own link is down."""

    def members(self, now=None):
        if not getattr(self, "down", False):
            return super().members(now)
        return {r["name"]: ("offline", r, dict(now=1.0, error="probe failed"), {}) for r in x86_hosts.records()}

    def test_the_request_waits_says_why_and_goes_on(self):
        marker = self.root_() / "waiting"
        self.down = True
        self.assertIsNone(self.step())
        self.assertEqual(self.sim.running(), [])
        self.assertIn("waiting for x86-munin, x86-thridi", json.loads(marker.read_bytes())["reason"])
        self.down = False
        self.step()
        self.assertEqual(len(self.sim.running()), 1)            # The smoke task.
        self.assertFalse(marker.exists())

    def test_a_host_that_flaps_for_a_long_time_costs_time_and_no_result(self):
        """2026-12-25: a lossy link, probes failing in bursts for half an hour. The budget is the probe's to give."""
        bare = [{k: v for k, v in r.items() if k != "mem_budget_mib"} for r in x86_hosts.records()]
        steps, waited = [0], 0

        def members(now=None):
            silent = steps[0] % 7 in (0, 1, 2, 4)               # Bursts, and a single miss.
            return {r["name"]: ("offline", r, dict(now=1.0, error="probe failed"), {}) if silent
                    else ("ready", r, self.row(r["name"]), {}) for r in bare}
        with patch.object(x86, "state", members):
            for steps[0] in range(80):
                for unit in self.sim.running():
                    self.sim.finish(unit)
                summary = self.step()                           # Unplaceable would be raised here.
                if summary:
                    break
                waited += (self.root_() / "waiting").exists()
        self.assertEqual((summary or {}).get("accepted"), self.tasks)
        self.assertGreater(waited, 3)
        self.assertFalse((self.root_() / "waiting").exists())

    def silent(self, **change):
        """The two hosts, munin silent; its record changed by `change`."""
        munin, thridi = (r for r in x86_hosts.records())
        munin = {k: v for k, v in {**munin, "loopback": True, **change}.items() if v is not None}
        return patch.object(x86, "state", lambda now=None: {
            MUNIN: ("offline", munin, dict(now=1.0, error="probe failed"), {}),
            THRIDI: ("ready", thridi, self.row(THRIDI), {})})

    def test_a_dropped_host_leaves_a_silent_one_that_is_waited_for(self):
        route, task = self.route(), self.ids[1]
        route.unsuited = {THRIDI}
        route.networks[task] = "loopback"                       # Only a probe shows it ready: the record says it has it.
        used = {task: {MUNIN + ".0"}}
        for change in ({}, dict(mem_budget_mib=None, max_tasks=None)):      # And a budget and cap only a probe gives.
            with self.subTest(change), self.silent(**change):
                self.assertEqual(route.stranded([task], used), {})
                self.assertIn("waiting for x86-munin", route.fits())
        with self.silent(loopback=False), self.assertRaises(job.Unplaceable):
            route.stranded([task], {})

    def test_the_wait_is_for_what_the_lane_may_fill(self):
        route, task = self.route(), self.ids[1]
        route.limits[task] = dict(route.limits[task], peak_ram_mib=16000)
        with self.silent():
            self.assertIsNone(route.fits())                     # Thridi answers and holds it.
            x86_book.set_headroom(THRIDI, 1000)
            self.assertIn("waiting for x86-munin", route.fits())


class Placement(Two):
    def test_loopback_class_left_nowhere(self):
        route = self.route()
        route.unsuited = {THRIDI}
        task = self.ids[1]
        route.networks[task] = "loopback"
        with patch.object(x86, "loopback_ready", lambda rec, row: rec["name"] == THRIDI):
            with self.assertRaisesRegex(job.Unplaceable, "loopback"):
                route.stranded([task], {})

    def test_the_dropped_host_is_not_held_for_the_primary_nor_emptied_for_it(self):
        want = dict(peak_ram_mib=448, scratch_mib=64, output_mib=8, network="none", avoid=[THRIDI])
        route = self.route(beside=[want])
        route.ready()
        self.assertFalse(route.holds_back(THRIDI))
        self.assertTrue(route.holds_back(MUNIN))
        row = dict(budget=9000, live=9000, held=0, disk=9000, slots={THRIDI + ".0"}, loopback=True, available=9000,
                   units=[])
        want = dict(want, now=True, timeout_seconds=1, tried=[], min_available_mib=0, peak_ram_mib=9500)
        unit = dict(unit="u", worker=THRIDI + ".1", peak=1000, disk=0, used=1000, work=1)
        self.assertEqual(x86_lane.choose([want], {THRIDI: dict(row, units=[unit], slots=set(row["slots"]))}), [])


class Soak(Two):
    """The same rule for a soak pass, and an interrupted unit is never a failure."""

    def soak(self):
        done = spool.enqueue("policy", workload=NAME)["id"]
        spool.save(dict(spool.get(done), status="completed", finished=1.0))
        (spool.path(done) / "result").write_text(json.dumps(dict(manifest=self.pin)))
        (self.root / "soaks.json").write_text(json.dumps(dict(soaks=[dict(
            workload=NAME, manifest=self.pin, priority=1, issue=19, stop="until-removed")])))
        p = patch.object(x86_lane, "LaneRoute",
                         side_effect=lambda name, spec, request, **kw: self.route(name=name, folder=request, **kw))
        p.start()
        self.addCleanup(p.stop)

    def tick(self):
        self.now[0] += 100
        spool.consume("policy", {}, None, None, lane=spool.X86)
        (self.folder,) = [k + "-1" for k in spool.ids() if spool.get(k).get("soak")]
        return spool.get(self.folder[:-2])

    def soak_thridi_batch(self):
        self.soak()
        self.tick()
        self.sim.finish(self.on(MUNIN)[0])
        self.free[MUNIN] = 0
        self.tick()
        self.free[MUNIN] = 40 << 20
        self.assertEqual(len(self.on(THRIDI)), 2)

    def test_a_soak_drops_the_host_and_shows_it_in_the_report(self):
        self.soak_thridi_batch()
        for unit in self.on(THRIDI):
            self.bad(unit)
        soak = self.tick()
        self.assertEqual(soak["status"], "running")
        self.assertEqual(list(self.unsuited()), [THRIDI])
        self.assertEqual(list(spool.report(soak["id"])["progress"]["unsuited"]), [THRIDI])

    def test_interrupted_units_are_not_failures(self):
        self.soak_thridi_batch()
        for unit in self.on(THRIDI):
            entry = x86_lane.inflight()[unit]
            (self.root_() / self.waves()[-1].name / (entry["worker"] + ".preempted")).write_text("{}")
        self.tick()
        self.tick()
        self.assertEqual(self.unsuited(), {})
        self.assertEqual(sum(x86_lane.ledger(self.waves())[0].values()), 1)      # The smoke alone.


if __name__ == "__main__":
    unittest.main()
