"""Offline tests for dispatch beside crediting (2026-12-22): a request that resumes stowed work starts its
other tasks at once, and the requests behind it step, while the stowed receipts are re-verified a slice a
pass. A fake clock makes each slice judge exactly one receipt."""
import contextlib
import itertools
import json
import unittest
from unittest.mock import patch

import general_job as job
import spool
import stow
import x86_lane
from test_general_flow import Session, manage
from test_general_job import NAME, dump
from test_side_by_side import SECOND, Two
from test_stow import rewrite
import test_x86_bundle as base
from test_x86_lane import Lane


class Crash(BaseException):
    """A kill in the middle of a slice."""


def one_a_slice(case):
    """stow.credit under a clock that lets each call judge one receipt; returns the judged receipts."""
    ticks, real = itertools.count(), stow.credit
    stow.SOURCES.clear()
    for p in (patch.object(stow, "SLICE", 1.0), patch.object(stow, "BUDGET", 1.0),
              patch.object(stow, "credit", lambda j, r, **kw: real(j, r, clock=lambda: next(ticks), **kw))):
        p.start()
        case.addCleanup(p.stop)
    judged, recheck = [], stow.recheck

    def counted(origin, where, task, *args, **kw):
        out = recheck(origin, where, task, *args, **kw)
        judged.append(task["id"])
        return out
    p = patch.object(stow, "recheck", counted)
    p.start()
    case.addCleanup(p.stop)
    return judged


class X86(Lane):
    """Eight tasks on a two-slot host. The first request accepts the smoke task and four others, then stops."""

    cap = 2

    def register(self):
        spec = base.x86_shaped(tasks=8)
        spec["bundle"]["sha256"] = job.digest(self.bundle)
        spec["resources"].update(timeout_seconds=7200, scratch_mib=64)
        self.spec = spec
        raw = dump(spec)
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(raw)
        job.REGISTRY[NAME] = self.pin = __import__("hashlib").sha256(raw).hexdigest()
        job.stage(NAME, self.bundle)

    def consume(self, times=1, finish=False):
        with patch.object(x86_lane, "LaneRoute",
                          side_effect=lambda name, spec, request, **kw: self.route(folder=request, **kw)):
            for _ in range(times):
                self.now[0] += 100
                spool.consume("policy", {}, None, None)
                if finish:
                    for unit in list(self.sim.running()):
                        self.sim.finish(unit)

    def drive(self, key):
        for _ in range(40):
            if spool.get(key)["status"] in spool.DONE:
                break
            self.consume(finish=True)
        return spool.get(key)

    def first_request(self):
        """A stopped request with four stowed receipts besides the smoke task."""
        key = spool.enqueue("policy", workload=NAME)["id"]
        while len(list((self.root / "jobs").glob(key + "-1/accepted/*.zip"))) < 5:
            self.consume(finish=True)
        stow.request_stop(key)
        for _ in range(4):
            self.consume(finish=True)
        self.assertEqual(spool.get(key)["failure"], "operator stop")
        got = {p.stem for p in (self.root / "jobs" / (key + "-1") / "accepted").glob("*.zip")}
        self.stowed = [t for t in self.ids[1:] if job.key(t) in got]
        self.assertGreaterEqual(len(self.stowed), 4)
        del self.sim.tasks[:]
        return key

    def second(self):
        self.first = self.first_request()
        key = spool.enqueue("policy", workload=NAME)["id"]
        self.folder = key + "-1"
        self.judged = one_a_slice(self)
        return key

    def attempt(self):
        return self.root / "jobs" / self.folder

    def carried(self):
        return json.loads((self.attempt() / "carried").read_bytes())["tasks"]

    def test_tasks_start_while_crediting_is_unfinished(self):
        key = self.second()
        self.consume()                                      # One receipt judged, and the smoke task goes out.
        self.assertEqual(self.tasks_running(), [self.ids[0]])
        self.finish_task(0)
        self.consume()
        self.assertTrue(stow.awaiting(self.attempt()))
        fresh = self.tasks_running()
        self.assertEqual(len(fresh), 1)                     # The ramp's next step: one.
        self.assertFalse(set(fresh) & set(self.stowed))
        progress = spool.report(key)["progress"]
        self.assertNotIn("crediting", progress)                                    # Work is out: it is running.
        self.assertEqual((progress["completed"], progress["carried"]), (3, 2))     # Two carried and the smoke.
        self.assertEqual(x86_lane.pace(15), x86_lane.PACE_MIN)                     # The next pass comes at once.

    def test_no_stowed_task_runs_again_and_the_counts_are_right(self):
        key = self.second()
        item = self.drive(key)
        self.assertEqual(item["status"], "completed", item)
        self.assertFalse(set(self.sim.tasks) & set(self.stowed))
        self.assertEqual(sorted(self.judged), sorted(self.stowed))                  # Each one verified once.
        out = spool.report(key)
        self.assertEqual((out["result"]["carried"], out["result"]["fresh"], out["result"]["accepted"]),
                         (len(self.stowed), 8 - len(self.stowed), 8))
        self.assertEqual(out["result"]["carried_from"], [self.first])

    def test_a_request_with_only_judging_left_does_not_complete_early(self):
        key = self.second()
        with patch.object(stow, "SLICE", 0.0):              # Nothing is judged while the fresh tasks run.
            self.consume(12, finish=True)
        self.assertEqual(spool.get(key)["status"], "running")
        self.assertEqual(self.drive(key)["status"], "completed")

    def test_crediting_shows_only_while_nothing_is_out(self):
        key = self.second()
        self.consume(finish=True)                           # The smoke task goes out and ends.
        with patch.object(x86_lane, "staged_here", return_value=False):     # Nothing new can start.
            self.consume()
        progress = spool.report(key)["progress"]
        self.assertEqual((progress["assigned"], progress["crediting"]), (0, True))

    def test_a_refused_receipt_has_its_task_run_after_all(self):
        first = self.first_request()
        bad = self.stowed[1]
        rewrite(self.root / "jobs" / (first + "-1") / "accepted" / (job.key(bad) + ".zip"), rss_kib=10**9)
        key = spool.enqueue("policy", workload=NAME)["id"]
        self.folder = key + "-1"
        one_a_slice(self)
        self.assertEqual(self.drive(key)["status"], "completed")
        self.assertEqual(self.sim.tasks.count(bad), 1)
        self.assertNotIn(job.key(bad), self.carried())
        self.assertEqual(spool.report(key)["result"]["carried"], len(self.stowed) - 1)

    def test_a_restart_in_the_middle_of_crediting(self):
        key = self.second()
        self.consume(2, finish=True)
        done = list(self.judged)
        self.assertTrue(0 < len(done) < len(self.stowed))
        stow.SOURCES.clear()                                # What a new process has: the disk alone.
        x86_lane.MEMO.clear()
        self.assertEqual(self.drive(key)["status"], "completed")
        self.assertEqual(sorted(self.judged), sorted(self.stowed))
        self.assertEqual(sorted(self.carried()), sorted(job.key(t) for t in self.stowed))

    def test_a_kill_between_the_link_and_the_record_is_judged_again(self):
        key = self.second()
        self.consume()
        real = stow.atomic

        def killed(path, payload):
            if path.name == "carried":
                raise Crash()
            real(path, payload)
        with patch.object(stow, "atomic", killed), self.assertRaises(Crash):
            self.consume()
        stow.SOURCES.clear()
        self.assertEqual(self.drive(key)["status"], "completed")
        self.assertEqual(spool.report(key)["result"]["carried"], len(self.stowed))
        self.assertFalse(set(self.sim.tasks) & set(self.stowed))

    def test_a_stop_during_crediting(self):
        key = self.second()
        self.consume()
        self.finish_task(0)
        self.consume()                                      # Fresh units are out, receipts still to judge.
        stow.request_stop(key)
        judged, started = len(self.judged), len(self.sim.tasks)
        self.consume(4, finish=True)
        item = spool.get(key)
        self.assertEqual((item["status"], item["failure"]), ("interrupted", "operator stop"))
        self.assertEqual((len(self.judged), len(self.sim.tasks)), (judged, started))
        third = spool.enqueue("policy", workload=NAME)["id"]        # Everything accepted so far resumes.
        self.folder = third + "-1"
        del self.sim.tasks[:]
        self.assertEqual(self.drive(third)["status"], "completed")
        self.assertFalse(set(self.sim.tasks) & set(self.stowed))
        self.assertEqual(spool.report(third)["result"]["accepted"], 8)

    def requeued(self, spoil=False):
        """A first request interrupted by a build change, so the second is in its chain."""
        first = spool.enqueue("policy", workload=NAME)["id"]
        while len(list((self.root / "jobs").glob(first + "-1/accepted/*.zip"))) < 5:
            self.consume(finish=True)
        got = {p.stem for p in (self.root / "jobs" / (first + "-1") / "accepted").glob("*.zip")}
        self.stowed = [t for t in self.ids[1:] if job.key(t) in got]
        if spoil:
            rewrite(self.root / "jobs" / (first + "-1") / "accepted" / (job.key(self.stowed[-1]) + ".zip"),
                    rss_kib=10**9)
        item = spool.get(first)
        item["build"] = "other"
        spool.save(item)
        del self.sim.tasks[:]
        self.judged = one_a_slice(self)
        self.consume()
        second = spool.get(first)["requeued_to"]
        self.folder = second + "-1"
        return second

    def test_a_chain_receipt_is_not_linked_before_it_is_judged(self):
        self.requeued()
        self.consume(2, finish=True)
        waiting = stow.awaiting(self.attempt())
        self.assertTrue(waiting)
        self.assertFalse(waiting & {p.stem for p in (self.attempt() / "accepted").glob("*.zip")})

    def test_a_refused_chain_receipt_is_not_linked_and_its_task_runs(self):
        second = self.requeued(spoil=True)
        bad = self.stowed[-1]
        self.assertEqual(self.drive(second)["status"], "completed")
        self.assertEqual(self.sim.tasks.count(bad), 1)
        self.assertNotIn(job.key(bad), self.carried())


class Behind(Two):
    def test_a_request_behind_one_that_is_crediting_starts(self):
        head = self.primary()
        self.tick()
        self.finish(NAME)
        self.tick()
        self.finish(NAME)
        self.tick()
        stow.request_stop(head)
        for unit in list(self.sim.running()):
            self.sim.finish(unit)
        self.tick()
        self.tick()
        self.assertEqual(spool.get(head)["status"], "interrupted")
        one_a_slice(self)
        head, second = spool.enqueue("policy", workload=NAME)["id"], spool.enqueue("policy", workload=SECOND)["id"]
        with patch.object(stow, "SLICE", 0.0):              # The head's receipts stay unjudged.
            for _ in range(6):      # Each smoke task first stops the soak that holds its room.
                self.tick()
        self.assertTrue(stow.awaiting(self.root / "jobs" / (head + "-1")))
        self.assertEqual(spool.get(second)["status"], "running")
        self.assertEqual(len(self.tasks_of(SECOND)), 1)


class Pi(Session):
    def first_request(self):
        real = self.play

        def play(what, names, folder, extra, halt=None):
            if len(self.runs) >= 10:
                (spool.path(self.key) / "stop").touch()
            return real(what, names, folder, extra, halt)
        with patch.object(manage, "play", play):
            self.consume()
            self.assertEqual(self.consume()["failure"], "operator stop")
        self.stowed = {task for _, task, _, _, _ in self.runs} - {self.smoke}
        del self.runs[:]

    def second(self):
        self.first_request()
        self.key = spool.enqueue("policy", workload=NAME)["id"]
        self.judged = one_a_slice(self)
        self.beside = []
        real = self.play

        def play(what, names, folder, extra, halt=None):
            if what == "general":
                self.beside.append(len(stow.awaiting(folder.parent)))
            return real(what, names, folder, extra, halt)
        p = patch.object(manage, "play", play)
        p.start()
        self.addCleanup(p.stop)

    def attempt(self):
        return self.root / "jobs" / (self.key + "-1")

    def drive(self):
        for _ in range(60):
            if spool.get(self.key)["status"] in spool.DONE:
                break
            self.consume()
        return spool.get(self.key)

    def ran(self):
        return [task for _, task, _, _, _ in self.runs]

    def test_boards_start_while_crediting_is_unfinished_and_no_stowed_task_runs_again(self):
        self.second()
        self.assertEqual(self.drive()["status"], "completed")
        self.assertGreater(self.beside[0], 0)                       # The first wave ran beside crediting.
        self.assertFalse(set(self.ran()) & self.stowed)
        self.assertEqual(sorted(self.judged), sorted(self.stowed))
        result = spool.report(self.key)["result"]
        self.assertEqual((result["carried"], result["fresh"], result["accepted"]),
                         (len(self.stowed), self.tasks - len(self.stowed), self.tasks))

    def test_a_refused_receipt_has_its_task_run_after_all(self):
        self.second()
        bad = sorted(self.stowed)[-1]
        row = next(t["params"]["row"] for t in self.spec["tasks"] if t["id"] == bad)
        refused = []

        def sandbox(stage, spec):
            argv = json.loads((stage["attempt"] / "argv.json").read_bytes())
            if argv[argv.index("--row") + 1] == row and not refused:
                refused.append(row)
                return 1
            return 0
        with patch.object(job, "sandbox", sandbox):
            self.assertEqual(self.drive()["status"], "completed")
        self.assertEqual(self.ran().count(bad), 1)
        self.assertEqual(spool.report(self.key)["result"]["carried"], len(self.stowed) - 1)

    def test_a_restart_and_a_stop_during_crediting(self):
        self.second()
        real = stow.recheck

        def drain_after(*args, **kw):
            if len(self.judged) == 3:
                self.wanted = True                                  # A command wants the lock: the flow drains.
            return real(*args, **kw)
        with patch.object(stow, "recheck", drain_after):
            self.assertEqual(self.consume()["status"], "running")
        self.assertTrue(stow.awaiting(self.attempt()))
        stow.SOURCES.clear()
        self.wanted = False
        stow.request_stop(self.key)
        judged = len(self.judged)
        self.assertEqual(self.consume()["failure"], "operator stop")
        self.assertEqual(len(self.judged), judged)


def load_tests(loader, tests, pattern):
    """Only this module's own tests: the imported harness classes run in their own modules."""
    suite = unittest.TestSuite()
    for case in (X86, Behind, Pi):
        for name in sorted(n for n in vars(case) if n.startswith("test_")):
            suite.addTest(case(name))
    return suite
