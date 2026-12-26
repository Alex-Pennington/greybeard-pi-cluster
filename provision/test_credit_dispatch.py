"""Offline tests for dispatch beside crediting (2026-12-22): a request that resumes stowed work starts its
other tasks at once, and the requests behind it step, while the stowed receipts are re-verified a slice a
pass. A fake clock makes each slice judge exactly one receipt. Since 2026-12-23 the slices run in their own
thread (stow.beside): an x86 pass here waits for its slice (settle) only to keep the counts deterministic."""
import contextlib
import itertools
import json
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import general_job as job
import spool
import general_flow as flow
import stow
import x86_lane
from test_general_flow import Session, manage
from test_general_job import NAME, dump
from test_side_by_side import SECOND, Two
from test_stow import rewrite
import test_x86_bundle as base
from test_x86_lane import Lane

REAL_CREDIT = stow.credit       # Under the real clock, a slice judges receipts until its budget or a stop.


class Crash(BaseException):
    """A kill in the middle of a slice."""


def settle():
    """Wait for the slices running now: what the next pass finds ended."""
    for slot in list(stow.BESIDE.values()):
        if slot.thread is not None:
            slot.thread.join()


def forget():
    """What a new process has: the disk alone. Every slice is ended first."""
    for root in list(stow.BESIDE):
        stow.halt(root)
    stow.SOURCES.clear()


def slices():
    """Crediting threads still alive."""
    return [t for t in threading.enumerate() if t.name.startswith("credit-")]


class Gate:
    """A verifier that does not answer until opened: job.sandbox blocks for every re-checked receipt (called
    from a credit- thread), and answers `code` or raises `error` once opened. `first`: the answer to the first
    re-checked receipt, at once. `landing`: for each receipt judged as it landed, whether crediting held off."""

    def __init__(self, case, real, code=0, error=None, first=None):
        self.opened, self.waiting, self.code, self.error, self.real = threading.Event(), [], code, error, real
        self.first, self.landing = first, []
        p = patch.object(job, "sandbox", self)
        p.start()
        case.addCleanup(p.stop)
        case.addCleanup(self.opened.set)

    def __call__(self, stage, spec):
        if threading.current_thread().name.startswith("credit-"):
            if self.first is not None:
                code, self.first = self.first, None
                return code
            self.waiting.append(1)
            self.opened.wait(30)
            if self.error is not None:
                raise self.error
            return self.code
        self.landing.append(stow._LANDING[0] > 0)
        return self.real(stage, spec) if callable(self.real) else self.real


def one_a_slice(case):
    """stow.credit under a clock that lets each call judge one receipt; returns the judged receipts."""
    ticks, real = itertools.count(), stow.credit
    forget()
    case.addCleanup(forget)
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

    def consume(self, times=1, finish=False, wait=True):
        with patch.object(x86_lane, "LaneRoute",
                          side_effect=lambda name, spec, request, **kw: self.route(folder=request, **kw)):
            for _ in range(times):
                self.now[0] += 100
                spool.consume("policy", {}, None, None)
                if wait:
                    settle()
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
        forget()                                            # What a new process has: the disk alone.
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
        with patch.object(stow, "atomic", killed):
            self.consume()                                  # The slice dies in its own thread,
        with self.assertRaises(Crash):
            self.consume()                                  # and the next pass raises what killed it.
        forget()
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


    # ---- crediting in its own thread (2026-12-23) ----

    def fresh(self):
        return [t for t in self.ids if t not in self.stowed]

    def test_new_tasks_go_out_while_the_verifier_does_not_answer(self):
        key = self.second()
        gate = Gate(self, 0)
        began = time.monotonic()
        for _ in range(12):
            self.consume(finish=True, wait=False)
        self.assertEqual(len(gate.waiting), 1)                  # One receipt held, and no second verifier.
        self.assertEqual(sorted(set(self.sim.tasks)), sorted(self.fresh()))     # Every other task ran.
        self.assertEqual(stow.awaiting(self.attempt()), {job.key(t) for t in self.stowed})
        self.assertEqual(spool.get(key)["status"], "running")   # It does not complete with receipts to judge.
        self.assertLess(time.monotonic() - began, 20)           # No pass waited for the verifier.
        self.assertTrue(gate.landing and all(gate.landing))     # Each landed receipt held crediting off.
        gate.opened.set()
        self.assertEqual(self.drive(key)["status"], "completed")
        self.assertEqual(sorted(self.sim.tasks), sorted(self.fresh()))
        self.assertEqual(sorted(self.carried()), sorted(job.key(t) for t in self.stowed))
        self.assertFalse(slices())
        self.assertFalse(stow.BESIDE)

    def test_a_receipt_the_verifier_times_out_on_runs_again(self):
        key = self.second()
        gate = Gate(self, 0, error=__import__("subprocess").TimeoutExpired("sudo", 1))
        gate.opened.set()
        self.assertEqual(self.drive(key)["status"], "completed")
        self.assertEqual(sorted(self.sim.tasks), sorted(self.ids))      # Refused, so each one ran fresh.
        self.assertEqual(self.carried(), {})
        self.assertFalse(slices())

    def ends_with(self, failure):
        key = self.second()
        with self.assertRaises(getattr(stow, failure, None) or getattr(job, failure)):     # Raised, as before.
            self.drive(key)
        item = spool.get(key)
        self.assertEqual((item["status"], item["failure"]), ("interrupted", failure))
        self.assertFalse(slices())
        self.assertFalse(stow.BESIDE)
        self.assertFalse(set(self.sim.tasks) & set(self.stowed))

    def test_an_unreachable_verifier_stops_the_request(self):
        Gate(self, 0, error=job.VerifierUnreachable("down")).opened.set()
        self.ends_with("VerifierUnreachable")

    def test_a_conflict_stops_the_request(self):
        real = stow.recheck

        def other(origin, where, task, *args, link_to=None, **kw):
            if task["id"] == self.stowed[-1] and not link_to.exists():
                link_to.write_bytes(b"another receipt")         # Lands by another route meanwhile.
            return real(origin, where, task, *args, link_to=link_to, **kw)
        p = patch.object(stow, "recheck", other)    # Stopped after one_a_slice's own patch of it.
        p.start()
        self.addCleanup(p.stop)
        self.ends_with("CarriedConflict")

    def crash_at(self, write):
        key = self.second()
        self.consume()
        atomic, link = stow.atomic, stow.link_verified

        def killed(path, payload):
            if path.name == write:
                raise Crash()
            atomic(path, payload)

        def linked(fd, target):
            link(fd, target)
            if write == "link":
                raise Crash()
        with patch.object(stow, "atomic", killed), patch.object(stow, "link_verified", linked):
            self.consume()
            with self.assertRaises(Crash):
                self.consume()
        forget()
        self.assertEqual(self.drive(key)["status"], "completed")
        out = spool.report(key)["result"]
        self.assertEqual((out["carried"], out["accepted"]), (len(self.stowed), 8))
        self.assertEqual(sorted(self.sim.tasks), sorted(self.fresh()))
        self.assertEqual(set(self.judged), set(self.stowed))

    def test_a_crash_after_a_link(self):
        self.crash_at("link")

    def test_a_crash_at_the_carried_write(self):
        self.crash_at("carried")

    def test_a_crash_at_the_credit_write(self):
        self.crash_at("credit")

    def test_a_crash_at_the_progress_write(self):
        self.crash_at("progress")

    def real_slices(self):
        """Slices under the real clock with a long budget: only a stop or a halt ends one early."""
        for p in (patch.object(stow, "credit", REAL_CREDIT), patch.object(stow, "SLICE", 60.0)):
            p.start()
            self.addCleanup(p.stop)

    def test_a_stop_while_a_receipt_is_being_rechecked(self):
        key = self.second()
        self.real_slices()
        gate = Gate(self, 0)
        self.consume(2, finish=True, wait=False)
        stow.request_stop(key)
        gate.opened.set()
        settle()                                                # No pass between: the slice sees the stop.
        self.assertEqual(len(gate.waiting), 1)
        self.consume(4, finish=True)
        item = spool.get(key)
        self.assertEqual((item["status"], item["failure"]), ("interrupted", "operator stop"))
        self.assertEqual(len(gate.waiting), 1)                  # The stop ended the slice before its next one.
        self.assertFalse(slices())
        self.assertFalse(stow.BESIDE)

    def test_a_build_change_while_a_receipt_is_being_rechecked(self):
        key = self.second()
        self.real_slices()
        gate = Gate(self, 0)
        self.consume(wait=False)                                # The smoke task is out.
        self.assertTrue(self.sim.running())
        item = spool.get(key)
        item["build"] = "other"
        spool.save(item)
        threading.Timer(.3, gate.opened.set).start()
        self.consume()          # Interrupted and requeued at once (hands_over): its crediting is halted first.
        self.assertEqual(spool.get(key)["status"], "interrupted")
        settle()
        self.assertEqual(len(gate.waiting), 1)
        self.assertFalse(slices())

    def test_the_candidates_are_fixed_before_the_first_step(self):
        self.second()
        held, real = threading.Event(), job.preflight
        self.addCleanup(held.set)

        def preflight():
            if threading.current_thread().name.startswith("credit-"):
                held.wait(30)                                   # The first slice is slow to begin.
            return real()
        with patch.object(job, "preflight", preflight):
            self.consume(wait=False)
            self.assertEqual(sorted(stow.awaiting(self.attempt())), sorted(job.key(t) for t in self.stowed))
            self.assertTrue((self.attempt() / "known").is_file())
            held.set()
            settle()

    def test_landing_comes_before_crediting(self):
        key = self.second()
        self.consume()
        judged = len(self.judged)
        with stow.landing():
            stow.beside(spool.get(key), self.attempt())
            time.sleep(.3)
            self.assertEqual(len(self.judged), judged)          # Waits while a receipt lands.
        settle()
        self.assertEqual(len(self.judged), judged + 1)


    # ---- the slice and the lane write the same files (stow.recording) ----

    def overlap(self, first, second, name):
        """Run first in a thread up to its write of `name`, with what it merged already read. Then run second
        in another, until it is done or waits for first's lock. Only then does first write."""
        reached, met, errors = threading.Event(), threading.Event(), []
        recording = stow.recording

        @contextlib.contextmanager
        def watched(root):
            lock = recording(root)
            if not lock.acquire(blocking=False):
                met.set()
                lock.acquire()
            try:
                yield
            finally:
                lock.release()

        def gated(real):
            def atomic(path, payload):
                if threading.current_thread() is threads[0] and path.name == name:
                    reached.set()
                    if not met.wait(30):
                        errors.append("the second writer neither ended nor waited")
                real(path, payload)
            return atomic

        def run(call, ended):
            try:
                call()
            except BaseException as error:      # noqa: BLE001  shown by the assertion below
                errors.append(error)
            finally:
                ended.set()
        threads = [threading.Thread(target=run, args=(first, reached), daemon=True),
                   threading.Thread(target=run, args=(second, met), daemon=True)]
        with patch.object(stow, "recording", watched), patch.object(stow, "atomic", gated(stow.atomic)), \
                patch.object(job, "atomic", gated(job.atomic)), patch.object(flow, "atomic", gated(flow.atomic)):
            threads[0].start()
            self.assertTrue(reached.wait(30))
            threads[1].start()
            for thread in threads:
                thread.join(60)
        self.assertEqual(errors, [])
        self.assertFalse(any(t.is_alive() for t in threads))

    def two_writers_of_carried(self, slice_first):
        key = self.second()
        self.consume()                                          # One receipt carried, the others to judge.
        before = self.carried()
        self.assertEqual(len(before), 1)
        # A unit of the chain that landed after the candidates were fixed: inherit links it, no slice does.
        late = job.key(self.fresh()[-1])
        origin = self.root / "jobs" / "1000000000000000000-00000000000a-1"
        (origin / "accepted").mkdir(parents=True)
        (origin / "context").write_bytes((self.attempt() / "context").read_bytes())
        (origin / "accepted" / (late + ".zip")).write_bytes(b"receipt")
        item = spool.get(key)
        writers = [lambda: stow.credit(item, self.attempt()), lambda: x86_lane.inherit(self.attempt(), self.spec)]
        with patch.object(x86_lane, "chain_folders", return_value=[origin]):
            self.overlap(*(writers if slice_first else reversed(writers)), "carried")
        self.assertEqual(len(self.judged), 2)
        self.assertEqual(self.carried(), {**before, job.key(self.judged[1]): self.first, late: origin.name[:-2]})
        record = json.loads((self.attempt() / "carried").read_bytes())
        self.assertEqual(record["sources"], sorted([self.first, origin.name[:-2]]))

    def test_inherit_during_a_save_loses_neither_entry(self):
        self.two_writers_of_carried(True)

    def test_a_save_during_inherit_loses_neither_entry(self):
        self.two_writers_of_carried(False)

    def two_writers_of_progress(self, lane, slice_first):
        """The slice judges every receipt left, so its save is the last one: nothing would correct it."""
        key = self.second()
        self.consume()
        root, item, out = self.attempt(), spool.get(key), 2 if slice_first else 0
        accepted = {p.stem for p in (root / "accepted").glob("*.zip")}
        self.assertEqual(len(accepted), 1)
        stow.atomic(root / "progress", json.dumps(dict(wave=1, assigned=0)))
        # What the flow holds in memory from before this slice.
        engine = SimpleNamespace(root=root, spec=self.spec, accepted=accepted, carried=set(self.carried()),
                                 crediting=stow.awaiting(root), next_index=3, last_failed=0,
                                 busy=lambda: set(range(out)))
        writers = [lambda: REAL_CREDIT(item, root, budget=60),
                   (lambda: x86_lane.progress(root, self.spec, accepted, out, 3)) if lane == "x86" else
                   (lambda: flow.Flow.progress(engine))]
        self.overlap(*(writers if slice_first else reversed(writers)), "progress")
        self.assertFalse(stow.awaiting(root))
        got = json.loads((root / "progress").read_bytes())
        self.assertEqual((got["assigned"], got["wave"], got["carried"], got["completed"], got.get("crediting", False)),
                         (out, 3, len(self.stowed), len(self.stowed), False))

    def test_x86_progress_during_a_save(self):
        self.two_writers_of_progress("x86", True)

    def test_a_save_during_x86_progress(self):
        self.two_writers_of_progress("x86", False)

    def test_flow_progress_during_a_save(self):
        self.two_writers_of_progress("flow", True)

    def test_a_save_during_flow_progress(self):
        self.two_writers_of_progress("flow", False)


class OneAtATime(unittest.TestCase):
    """Two requests crediting at once, in two lanes: one slice runs at a time in the process, so one crediting
    verifier, and a slice ends before its next receipt when it is halted."""

    def test_one_slice_at_a_time_and_halt_leaves_nothing(self):
        busy, peak, lock = [0], [0], threading.Lock()

        def credit(job_, root, budget=None, pause=None, **kw):
            if budget == 0:
                return False                        # The first look: candidates fixed, nothing judged.
            for _ in range(3):
                if pause():
                    return False
                with lock:
                    busy[0] += 1
                    peak[0] = max(peak[0], busy[0])
                time.sleep(.02)
                with lock:
                    busy[0] -= 1
            return False
        roots = [stow.Path("/nonexistent/a-1"), stow.Path("/nonexistent/b-1")]
        self.addCleanup(lambda: [stow.halt(r) for r in roots])
        with patch.object(stow, "credit", credit), patch.object(job, "staged_bundle"), \
                patch.object(job, "bundle_path"), patch.object(job, "approved", return_value=(
                    dict(bundle=dict(sha256="0" * 64)), "pin")):
            for _ in range(10):
                for root in roots:
                    self.assertFalse(stow.beside(dict(workload=NAME), root))
                time.sleep(.01)
            for root in roots:
                stow.halt(root)
        self.assertEqual(peak, [1])
        self.assertFalse(slices())
        self.assertFalse(stow.BESIDE)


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
            if what in ("general", "general_slots"):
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
        forget()
        self.wanted = False
        stow.request_stop(self.key)
        judged = len(self.judged)
        self.assertEqual(self.consume()["failure"], "operator stop")
        self.assertEqual(len(self.judged), judged)


    # ---- crediting in its own thread (2026-12-23) ----

    def test_boards_take_new_tasks_while_the_verifier_does_not_answer(self):
        self.second()
        gate, seen = Gate(self, 0), []
        fresh = self.tasks - len(self.stowed)
        real = manage.play

        def play(what, names, folder, extra, halt=None):
            out = real(what, names, folder, extra, halt)
            if what in ("general", "general_slots") and len(self.runs) >= fresh and not seen:
                seen.append((len(gate.waiting), len(stow.awaiting(folder.parent))))
                gate.opened.set()
            return out
        with patch.object(manage, "play", play):
            self.assertEqual(self.drive()["status"], "completed")
        # Every fresh task ran while the first stowed receipt was still with the verifier.
        self.assertEqual(seen, [(1, len(self.stowed))])
        self.assertTrue(gate.landing and all(gate.landing))     # Each landed receipt held crediting off.
        self.assertFalse(set(self.ran()) & self.stowed)
        self.assertEqual(spool.report(self.key)["result"]["carried"], len(self.stowed))
        self.assertFalse(slices())
        self.assertFalse(stow.BESIDE)

    def test_a_refused_receipt_runs_while_crediting_goes_on(self):
        self.second()
        gate, seen = Gate(self, 0, first=1), []
        refused = []
        real_recheck, real_play = stow.recheck, manage.play

        def recheck(origin, where, task, *args, **kw):
            out = real_recheck(origin, where, task, *args, **kw)
            if not out[0]:
                refused.append(task["id"])
            return out

        def play(what, names, folder, extra, halt=None):
            out = real_play(what, names, folder, extra, halt)
            if what in ("general", "general_slots") and refused and refused[0] in self.ran() and not seen:
                seen.append(len(gate.waiting))
                gate.opened.set()
            return out
        with patch.object(stow, "recheck", recheck), patch.object(manage, "play", play):
            timer = threading.Timer(20, gate.opened.set)     # Only if the refused task never runs.
            timer.daemon = True
            timer.start()
            self.addCleanup(timer.cancel)
            self.assertEqual(self.drive()["status"], "completed")
        self.assertEqual(seen, [1])     # It ran while the next receipt was still with the verifier.
        self.assertEqual(self.ran().count(refused[0]), 1)

    def test_a_receipt_the_verifier_times_out_on_runs_again(self):
        self.second()
        Gate(self, 0, error=__import__("subprocess").TimeoutExpired("sudo", 1)).opened.set()
        self.assertEqual(self.drive()["status"], "completed")
        self.assertEqual(sorted(self.ran()), sorted(self.ids))
        self.assertEqual(spool.report(self.key)["result"]["carried"], 0)
        self.assertFalse(slices())

    def ends_with(self, failure):
        self.second()
        with self.assertRaises(getattr(stow, failure, None) or getattr(job, failure)):     # Raised, as before.
            self.drive()
        item = spool.get(self.key)
        self.assertEqual((item["status"], item["failure"]), ("interrupted", failure))
        self.assertFalse(slices())
        self.assertFalse(stow.BESIDE)
        self.assertFalse(set(self.ran()) & self.stowed)

    def test_an_unreachable_verifier_stops_the_request(self):
        Gate(self, 0, error=job.VerifierUnreachable("down")).opened.set()
        self.ends_with("VerifierUnreachable")

    def test_a_conflict_stops_the_request(self):
        real = stow.recheck

        def other(origin, where, task, *args, link_to=None, **kw):
            if task["id"] == max(self.stowed) and not link_to.exists():
                link_to.write_bytes(b"another receipt")
            return real(origin, where, task, *args, link_to=link_to, **kw)
        p = patch.object(stow, "recheck", other)    # Stopped after one_a_slice's own patch of it.
        p.start()
        self.addCleanup(p.stop)
        self.ends_with("CarriedConflict")

    def test_a_fault_that_persists_drains(self):
        self.second()
        real = stow.recheck

        def broken(*args, **kw):
            raise RuntimeError("not a verdict")
        with patch.object(stow, "recheck", broken), patch.object(flow, "FAULT_PATIENCE", .3), \
                patch.object(stow, "RETRY", .05):
            item = self.consume()
        self.assertEqual((item["status"], item.get("fault_drains")), ("running", 1))
        self.assertTrue(stow.awaiting(self.attempt()))
        self.assertFalse(slices())
        with patch.object(stow, "recheck", real):
            self.assertEqual(self.drive()["status"], "completed")

    def crash_at(self, write):
        self.second()
        atomic, link = stow.atomic, stow.link_verified

        def killed(path, payload):
            if path.name == write and len(self.judged) >= 2:
                raise Crash()
            atomic(path, payload)

        def linked(fd, target):
            link(fd, target)
            if write == "link" and len(self.judged) >= 2:
                raise Crash()
        with patch.object(stow, "atomic", killed), patch.object(stow, "link_verified", linked), \
                self.assertRaises(Crash):
            self.consume()
        self.assertFalse(slices())
        self.assertFalse(stow.BESIDE)       # The flow ended its crediting on the way out.
        forget()
        self.assertEqual(self.drive()["status"], "completed")
        result = spool.report(self.key)["result"]
        self.assertEqual((result["carried"], result["accepted"]), (len(self.stowed), self.tasks))
        self.assertFalse(set(self.ran()) & self.stowed)

    def test_a_crash_after_a_link(self):
        self.crash_at("link")

    def test_a_crash_at_the_carried_write(self):
        self.crash_at("carried")

    def test_a_crash_at_the_credit_write(self):
        self.crash_at("credit")

    def test_a_crash_at_the_progress_write(self):
        self.crash_at("progress")

    def real_slices(self):
        for p in (patch.object(stow, "credit", REAL_CREDIT), patch.object(stow, "SLICE", 60.0)):
            p.start()
            self.addCleanup(p.stop)

    def test_a_drain_while_a_receipt_is_being_rechecked(self):
        self.second()
        self.real_slices()
        self.default = .5           # The waves in flight outlast the drain.
        gate = Gate(self, 0)
        real = manage.play

        def play(what, names, folder, extra, halt=None):
            if gate.waiting and len(self.runs) >= 2 and not self.wanted:
                self.wanted = True                              # A command wants the lock: the flow drains.
                threading.Timer(.2, gate.opened.set).start()
            return real(what, names, folder, extra, halt)
        with patch.object(manage, "play", play):
            self.assertEqual(self.consume()["status"], "running")
        self.assertEqual(len(gate.waiting), 1)                  # Nothing more was re-checked once it drained.
        self.assertFalse(slices())

    def test_a_stop_while_a_receipt_is_being_rechecked(self):
        self.second()
        self.real_slices()
        gate = Gate(self, 0)
        real = manage.play

        def play(what, names, folder, extra, halt=None):
            if gate.waiting and len(self.runs) >= 4:
                (spool.path(self.key) / "stop").touch()
                threading.Timer(.3, gate.opened.set).start()
            return real(what, names, folder, extra, halt)
        with patch.object(manage, "play", play):
            self.assertEqual(self.consume()["status"], "running")      # Drained.
            self.assertFalse(slices())
            self.assertEqual(self.consume()["failure"], "operator stop")
        self.assertEqual(len(gate.waiting), 1)
        self.assertFalse(slices())


def load_tests(loader, tests, pattern):
    """Only this module's own tests: the imported harness classes run in their own modules."""
    suite = unittest.TestSuite()
    for case in (X86, OneAtATime, Behind, Pi):
        for name in sorted(n for n in vars(case) if n.startswith("test_")):
            suite.addTest(case(name))
    return suite
