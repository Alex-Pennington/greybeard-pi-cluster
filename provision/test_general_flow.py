"""Offline tests for continuous dispatch on the Pi lane (general_flow.py). Boards are threads of a fake play:
each writes its receipt when its task's time is up, so waves really overlap."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

import general_flow as flow
import general_job as job
import manage
import spool
import stow
from test_general_job import NAME, Staged, dump, issue1_shaped

FOLDER = "1000000000000000000-000000000001-1"


class Hooks:
    """The manager's view, as general_flow uses it."""

    def __init__(self, case):
        self.case, self.reason, self.chore = case, None, []

    def state(self):
        return {n: (self.case.status.get(n, "ready"), dict(boot="boot-" + n, available=800000))
                for n in self.case.boards}

    def facts(self, name):
        return dict(available=800000)

    def tolerated(self):
        return frozenset()

    def yield_reason(self):
        return self.reason

    def stale(self):
        return None

    def progressed(self):
        self.faulted = 0

    def fault_drain(self):
        self.faulted = getattr(self, "faulted", 0) + 1
        return self.faulted

    def chores(self, busy, claim, unclaim):
        self.chore.append(busy())


class Case(Staged):
    tasks = 40
    boards_count = 12

    def setUp(self):
        super().setUp()
        spec = issue1_shaped()
        spec["tasks"] = spec["tasks"][:self.tasks]
        spec["commands"] = {g: spec["commands"][g] for g in {t["group"] for t in spec["tasks"]}}
        spec["bundle"]["sha256"] = job.digest(self.bundle)
        self.spec = spec
        raw = dump(spec)
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(raw)
        import hashlib
        job.REGISTRY[NAME] = hashlib.sha256(raw).hexdigest()
        job.stage(NAME, self.bundle)
        (self.root / "stage").mkdir()
        self.boards = ["b%02d" % i for i in range(self.boards_count)]
        self.status = {}
        self.hooks = Hooks(self)
        self.ids = [t["id"] for t in spec["tasks"]]
        self.smoke = self.ids[0]
        self.seconds = {}               # task -> how long it runs
        self.default = .02
        self.bad = set()                # tasks whose receipt the verifier refuses
        self.dead = set()               # boards that never return a receipt
        self.stopped, self.killed = set(), threading.Event()
        self.running, self.runs, self.log = {}, [], []     # runs: (board, task, wave, start, end)
        self.lock = threading.Lock()
        for p in (patch.object(manage, "play", self.play), patch.object(job, "STAGE", self.root / "stage"),
                  patch.object(job, "sandbox", return_value=0), patch.object(job, "preflight"),
                  patch("subprocess.check_output", return_value="rev"),
                  patch.object(flow, "GRACE", 0), patch.object(flow, "TICK", .01), patch.object(flow, "COALESCE", .03),
                  patch.object(job, "PREEMPT_POLL", .01), patch.object(job, "PREEMPT_SWEEP", .01),
                  patch.object(job, "PREEMPT_DRAIN", .5),
                  patch.object(flow, "RAMP_PATIENCE", .3)):
            p.start()
            self.addCleanup(p.stop)

    def audit(self, names):
        return self.root, sorted(names)

    def play(self, what, names, folder, extra, halt=None):
        if what == "general_stop":
            with self.lock:
                self.log.append(("stop", sorted(names)))
                self.stopped |= set(names)
            return {n: 1 for n in names if n not in self.dead}
        plan = json.loads((folder / "plan").read_bytes())
        if plan["action"] == "cleanup":
            return names
        left = dict(plan["assignments"])
        start = time.monotonic()
        with self.lock:
            for name, row in left.items():
                assert name not in self.running, "two tasks at once on " + name
                self.running[name] = row["task"]
                self.stopped.discard(name)
        ends = {n: start + (self.seconds.get(r["task"], self.default)) for n, r in left.items()}
        while left:
            for name in list(left):
                stopped = name in self.stopped
                if not stopped and not self.killed.is_set() and time.monotonic() < ends[name]:
                    continue
                row = left.pop(name)
                with self.lock:
                    self.running.pop(name)
                    self.runs.append((name, row["task"], folder.name, start, time.monotonic()))
                if not stopped and not self.killed.is_set() and name not in self.dead:
                    self.receipt(plan, folder, name, row)
            if halt is not None and halt.is_set():
                break
            time.sleep(.005)
        return names

    def receipt(self, plan, folder, name, row):
        metrics = dict(name=name, boot=row["boot"], task=row["task"], key=row["key"], argv=row["argv"],
                       bundle=plan["artifact"], arch="aarch64", exit=0, affinity=[0], rss_kib=1000,
                       wall=2.0, polls=3, output_bytes=10, tolerate_power=False,
                       samples=[dict(flags="throttled=0x0", temp=50000, available=600000, swap=0, carrier=1)] * 2)
        if row["task"] in self.bad:
            metrics.update(failure="ValueError", reason="Health")
        with zipfile.ZipFile(folder / (name + ".zip"), "w") as z:
            z.writestr("attempt/exit", "0\n")
            z.writestr("metrics.json", json.dumps(metrics))

    def submit(self, preempt=None):
        return job.submit({}, self.audit, FOLDER, NAME, preempt=preempt, flow=self.hooks)

    @property
    def folder(self):
        return self.root / "jobs" / FOLDER

    def waves(self):
        return sorted(p.parent for p in self.folder.glob("wave-*/plan"))

    def read(self, path):
        return json.loads(path.read_bytes())

    def assert_each_board_runs_one_task_at_a_time(self):
        by_board = {}
        for board, task, wave, start, end in self.runs:
            by_board.setdefault(board, []).append((start, end))
        for spans in by_board.values():
            spans.sort()
            for (_, end), (start, _) in zip(spans, spans[1:]):
                self.assertLessEqual(end, start)


class DispatchConfig(unittest.TestCase):
    LINE = "internal_poll_interval = 0.02\n"

    def test_it_is_the_policy_config_with_a_slower_poll(self):
        text = Path(flow.__file__).resolve().parent / "dispatch.cfg"
        self.assertEqual(text.read_text().count(self.LINE), 1)
        self.assertEqual(text.read_text().replace(self.LINE, ""), text.with_name("ansible.cfg").read_text())
        self.assertIn("dispatch.cfg", job.CODE)
        self.assertNotIn("dispatch.cfg", manage.POLICY)


class Overlap(Case):
    def test_a_slow_task_holds_one_board_and_no_other(self):
        slow = self.ids[5]
        self.seconds = {slow: 1.5}
        out = self.submit()
        self.assertEqual(out["accepted"], self.tasks)
        self.assertEqual(sorted(t for _, t, *_ in self.runs), sorted(self.ids))    # each task once
        self.assert_each_board_runs_one_task_at_a_time()
        slow_run = next(r for r in self.runs if r[1] == slow)
        # Boards that shared the slow task's wave took new tasks while it still ran.
        mates = {r[0] for r in self.runs if r[2] == slow_run[2] and r[1] != slow}
        self.assertTrue(mates)
        self.assertTrue([r for r in self.runs if r[0] in mates and slow_run[3] < r[3] < slow_run[4]])
        self.assertTrue(all((w / "checked").exists() for w in self.waves()))
        self.assertEqual(out["waves"], len(self.waves()))
        self.assertTrue(self.hooks.chore)

    def test_the_ramp_bounds_the_tasks_in_flight(self):
        seen = []
        real = self.play

        def play(what, names, folder, extra, halt=None):
            if what in ("general", "general_slots") and self.read(folder / "plan")["action"] != "cleanup":
                seen.append((len(self.running) + len(names), len(list((self.folder / "accepted").glob("*.zip")))))
            return real(what, names, folder, extra, halt)
        with patch.object(manage, "play", play):
            self.submit()
        self.assertEqual(seen[0], (1, 0))                    # the smoke task alone
        for inflight, done in seen:
            self.assertLessEqual(inflight, job.ramp_size(done, self.boards_count))
        self.assertGreater(max(n for n, _ in seen), 4)

    def test_a_failed_ramp_task_does_not_hold_the_request_at_one_board(self):
        self.bad = {self.ids[1]}
        self.seconds = {self.ids[1]: .05}
        out = self.submit()
        self.assertEqual(list(out["failed_tasks"]), [self.ids[1]])
        first = sorted((r for r in self.runs), key=lambda r: r[3])
        self.assertEqual([r[1] for r in first[:2]], [self.smoke, self.ids[1]])
        self.assertGreater(len(self.read(self.waves()[2] / "plan")["assignments"]), 1)
        boards = [r[0] for r in self.runs if r[1] == self.ids[1]]
        self.assertEqual((len(boards), len(set(boards))), (3, 3))

    def test_a_board_lost_mid_wave_costs_one_attempt_and_holds_nobody(self):
        self.default = .03
        self.dead = {"b00"}                                  # first in order: it takes the smoke task
        out = self.submit()
        self.assertEqual(out["accepted"], self.tasks)
        lost = [w for w in self.waves() if "b00" in self.read(w / "checked")["failed"]]
        self.assertTrue(lost)
        self.assert_each_board_runs_one_task_at_a_time()


class Settled(Case):
    LOG = """
PLAY [Dispatch one wave] ****
TASK [Return the attempt directory, log and resource evidence] ***
changed: [gb-0]
changed: [gb-1]
TASK [Require a completed worker process] ***
ok: [gb-0] => {"changed": false}
TASK [Return the attempt directory, log and resource evidence] ***
changed: [gb-2]
fatal: [gb-3]: FAILED! => {}
TASK [Require a completed worker process] ***
fatal: [gb-4]: FAILED! => {"censored": "hidden"}
PLAY RECAP ***
ok: [gb-5]
"""

    def test_a_board_is_done_only_after_the_plays_last_step(self):
        log = self.root / "log"
        self.assertEqual(flow.ended(log), set())
        log.write_text(self.LOG)
        self.assertEqual(flow.ended(log), {"gb-0", "gb-4"})
        import yaml
        tasks = yaml.safe_load((Path(flow.__file__).parent / "general.yml").read_text())[0]["tasks"]
        names = [t["name"] for t in tasks[-1]["block"]]
        self.assertEqual(names[-2:], ["Remove only the fetched copy from RAM", flow.LAST_STEP])

    def early(self, told):
        """Whether the mates of a slow task got a new one while it ran, with an age limit nobody reaches."""
        slow = self.ids[5]
        self.seconds = {slow: 2}
        real = self.receipt

        def receipt(plan, folder, name, row):
            real(plan, folder, name, row)
            if told:
                with self.lock, (folder / "log").open("a") as log:
                    log.write("TASK [%s] ***\nok: [%s]\n" % (flow.LAST_STEP, name))
        with patch.object(self, "receipt", receipt), patch.object(flow, "GRACE", 60):
            self.assertEqual(self.submit()["accepted"], self.tasks)
        run = next(r for r in self.runs if r[1] == slow)
        mates = {r[0] for r in self.runs if r[2] == run[2] and r[1] != slow}
        self.assertTrue(mates)
        return any(r[0] in mates and run[3] < r[3] < run[4] for r in self.runs)

    def test_a_receipt_counts_at_once_when_the_play_is_through_with_the_board(self):
        self.assertTrue(self.early(True))

    def test_a_receipt_waits_for_its_age_when_the_log_does_not_say_so(self):
        self.assertFalse(self.early(False))


class LongRampTask(Case):
    def test_a_long_ramp_task_stops_counting_against_the_ramp(self):
        long = self.ids[1]
        self.seconds = {long: 3}
        self.submit()
        run = next(r for r in self.runs if r[1] == long)
        during = [r for r in self.runs if run[3] < r[3] < run[4] - .5]
        self.assertGreater(len(during), 10)


class Drain(Case):
    def test_a_reason_to_yield_starts_nothing_new_and_finishes_what_runs(self):
        real = self.play

        def play(what, names, folder, extra, halt=None):
            if len(list((self.folder / "accepted").glob("*.zip"))) >= 6:
                self.hooks.reason = "another primary is now first"
            return real(what, names, folder, extra, halt)
        with patch.object(manage, "play", play):
            self.assertIsNone(self.submit())
        self.assertFalse(self.running)
        self.assertTrue(all((w / "checked").exists() for w in self.waves()))
        self.assertLess(len(list((self.folder / "accepted").glob("*.zip"))), self.tasks)
        started = len(self.runs)
        self.hooks.reason = None
        self.assertEqual(self.submit()["accepted"], self.tasks)
        self.assertEqual(len(self.runs), self.tasks)          # nothing ran twice
        self.assertGreater(len(self.runs), started)

    def test_a_claimed_board_is_never_planned(self):
        real = flow.Flow.__init__

        def init(engine, *args, **kwargs):
            real(engine, *args, **kwargs)
            self.assertTrue(engine.claim("b03"))
        with patch.object(flow.Flow, "__init__", init):
            self.submit()
        self.assertNotIn("b03", {r[0] for r in self.runs})

    def test_a_broken_build_stops_and_nothing_is_left_running(self):
        self.bad = set(self.ids[1:])
        with self.assertRaises(ValueError):
            self.submit()
        self.assertFalse(self.running)
        self.assertLess(len(self.runs), 2 * flow.FAIL_STREAK + 16)


    def test_a_long_block_of_bad_tasks_does_not_end_a_request_with_many_verified_results(self):
        self.bad = set(self.ids[10:22])             # 12 in a row, more than FAIL_STREAK
        real = flow.Flow.proven
        with patch.object(flow.Flow, "proven", lambda engine: real(engine) + 200):
            summary = self.submit()
        self.assertEqual(set(summary["failed_tasks"]), self.bad)
        self.assertEqual(summary["accepted"], self.tasks - len(self.bad))

    def test_a_failed_retry_is_not_counted_again(self):
        engine = object.__new__(flow.Flow)
        engine.used, engine.silent, engine.previous = set(), {}, {"t": set()}
        engine.attempts, engine.outcomes, engine.tried = {"t": 0}, [], set()
        engine.streak = engine.last_failed = 0
        engine.known = {"old"}
        for board in ("a", "b", "c"):
            engine.account(board, dict(task="t", key="k"), ["ValueError", "bad"])
        self.assertEqual((engine.streak, engine.last_failed, engine.attempts["t"]), (1, 3, 3))
        # Nor is a task that failed in an earlier request, but it does not end the streak either.
        engine.attempts["old"], engine.previous["old"] = 0, set()
        engine.account("d", dict(task="old", key="k"), ["ValueError", "bad"])
        self.assertEqual((engine.streak, engine.last_failed, engine.attempts["old"]), (1, 4, 1))


class Restart(Case):
    def test_a_restart_amid_overlapping_waves_keeps_every_landed_receipt_and_charges_no_attempt(self):
        class Killed(BaseException):
            pass
        slow = self.ids[4:8]
        self.seconds = {t: 30 for t in slow}
        real = flow.Flow.land

        def land(engine):
            out = real(engine)
            if len(engine.open) >= 3 and len(engine.accepted) >= 12:
                self.killed.set()        # the process dies: its plays end with nothing more fetched
                raise Killed()
            return out
        with patch.object(flow.Flow, "land", land), self.assertRaises(Killed):
            self.submit()
        self.killed.clear()
        self.seconds = {}
        unchecked = [w for w in self.waves() if not (w / "checked").exists()]
        self.assertGreaterEqual(len(unchecked), 2)
        kept = {p.stem for p in (self.folder / "accepted").glob("*.zip")}
        self.assertGreaterEqual(len(kept), 12)
        ran = len(self.runs)
        self.running.clear()
        with patch.object(job, "RUN_ID", "a new process"):
            out = self.submit()
        self.assertEqual(out["accepted"], self.tasks)
        stops = [names for what, names in self.log if what == "stop"]
        self.assertTrue(stops)                               # the orphaned tasks were stopped
        lost = [n for w in unchecked for n in self.read(w / "checked")["lost"]]
        self.assertTrue(lost)
        self.assertEqual(sum(len(self.read(w / "checked")["failed"]) for w in self.waves()), 0)
        again = [r for r in self.runs[ran:] if job.key(r[1]) in kept]
        self.assertEqual(again, [])                          # a landed receipt is never run again


class Preempted(Case):
    def test_a_first_pass_cuts_every_wave_in_flight_short(self):
        self.seconds = {t: 30 for t in self.ids[3:8]}
        seen = []

        def preempt():
            done = len(list((self.folder / "accepted").glob("*.zip")))
            if done >= 14:
                seen.append(sum(not (w / "checked").exists() for w in self.waves()))
                return "1000000000000000009-000000000009"
        started = time.monotonic()
        self.assertIsNone(self.submit(preempt))
        self.assertLess(time.monotonic() - started, 15)
        self.assertGreaterEqual(seen[0], 2)
        self.assertFalse(self.running)
        cut = [w for w in self.waves() if (w / "preempted").exists()]
        self.assertGreaterEqual(len(cut), 2)
        self.assertTrue(all((w / "checked").exists() for w in self.waves()))
        self.assertTrue(any(self.read(w / "checked")["lost"] for w in cut))
        self.assertEqual(sum(len(self.read(w / "checked")["failed"]) for w in self.waves()), 0)
        self.assertEqual({n for w in cut for n in self.read(w / "preempted")["unconfirmed"]}, set())


class Session(Case):
    """Through spool.consume, as the manager's lane runs it."""

    def setUp(self):
        super().setUp()
        self.wanted = self.held = False
        case = self

        class Live:
            def state(self):
                return case.hooks.state()

            def facts(self, name):
                return case.hooks.facts(name)

            def released(self, version):
                return True

            def lock_wanted(self):
                return case.wanted

            def held(self):
                return case.held

            def chores(self, busy, claim, unclaim):
                pass
        self.live = Live()
        patcher = patch.object(stow, "POOL", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.key = spool.enqueue("policy", workload=NAME)["id"]

    def consume(self):
        spool.consume("policy", self.hooks.state(), self.audit, None, lane=job.ARM64, live=self.live)
        return spool.get(self.key)

    def test_one_call_runs_the_whole_request(self):
        self.assertEqual(self.consume()["status"], "completed")
        self.assertEqual(len(self.runs), self.tasks)

    def test_a_stop_drains_and_the_next_pass_ends_it(self):
        real = self.play

        def play(what, names, folder, extra, halt=None):
            if len(self.runs) >= 6:
                (spool.path(self.key) / "stop").touch()
            return real(what, names, folder, extra, halt)
        with patch.object(manage, "play", play):
            self.assertEqual(self.consume()["status"], "running")
            self.assertFalse(self.running)
            ran = len(self.runs)
            self.assertLess(ran, self.tasks)
            done = self.consume()
        self.assertEqual((done["status"], done["failure"]), ("interrupted", "operator stop"))
        self.assertEqual((len(self.runs), done["stowed"]), (ran, ran))

    def test_a_waiting_command_and_another_primary_drain(self):
        session = spool.PiSession(self.live, "policy", spool.get(self.key))
        session.job["build"] = job.fingerprint("policy", NAME)
        self.assertIsNone(session.yield_reason())
        self.wanted = True
        self.assertIn("lock", session.yield_reason())
        self.wanted = False
        with patch.object(spool, "next_job", return_value=dict(id="other")):
            self.assertIn("first", session.yield_reason())
        session.next_build = 0
        session.job["build"] = "old"
        self.assertIn("build", session.yield_reason())


class Replay(Session):
    """The 2026-12-23 requeue: the good results are credited, and what is left is a block of tasks that failed in
    the earlier request, first in the plan, then twelve new ones."""
    tasks, boards_count = 152, 40
    test_one_call_runs_the_whole_request = test_a_stop_drains_and_the_next_pass_ends_it = None      # Session's own
    test_a_waiting_command_and_another_primary_drain = None

    def setUp(self):
        super().setUp()
        self.old, self.new = set(self.ids[5:140]), set(self.ids[140:])
        self.bad = set(self.old)
        with patch.object(job, "fail_limit", return_value=1000), patch.object(job, "systemic", return_value=False):
            self.assertEqual(self.consume()["status"], "completed")
        self.origin = self.root / "jobs" / (self.key + "-1")
        for task in self.new:                   # As if the earlier request had stopped before these.
            (self.origin / "accepted" / (job.key(task) + ".zip")).unlink()
        self.key = spool.enqueue("policy", workload=NAME)["id"]
        self.runs.clear()

    def test_more_than_128_known_failures_in_a_row_do_not_stop_the_request(self):
        self.assertGreater(len(self.old), job.FAIL_WINDOW_MAX)
        self.assertEqual(self.consume()["status"], "completed")
        result = spool.report(self.key)["result"]
        self.assertEqual(set(result["failed_tasks"]), self.old)
        self.assertEqual(sum(r[1] in self.old for r in self.runs), len(self.old) * job.ATTEMPTS)
        # The smoke task, then every new task, then the known ones.
        order = [r["task"] for w in sorted((self.root / "jobs" / (self.key + "-1")).glob("wave-*/plan"))
                 for r in sorted(self.read(w)["assignments"].values(), key=lambda r: r["task"] in self.old)]
        self.assertEqual(order[0], self.smoke)
        self.assertEqual(set(order[1:13]), self.new)

    def test_a_restart_amid_known_failures_goes_on(self):
        real = self.play

        def play(what, names, folder, extra, halt=None):
            self.wanted = len(self.runs) >= 300         # most of the known tasks have used their attempts
            return real(what, names, folder, extra, halt)
        with patch.object(manage, "play", play):
            self.assertEqual(self.consume()["status"], "running")
        self.wanted = False
        shutil.rmtree(self.origin)
        stow.SOURCES.clear()
        self.assertEqual(self.consume()["status"], "completed")

    def test_new_tasks_that_all_fail_stop_it_as_before(self):
        self.bad |= self.new
        with self.assertRaises(ValueError):
            self.consume()
        self.assertIn(spool.get(self.key)["failure"], ("ValueError", "InvalidEvidence"))
        self.assertLess(len(self.runs), 2 * flow.FAIL_STREAK + 48)

    def test_only_new_tasks_count_in_the_whole_wave_rule(self):
        def stops(new, known, failed):
            engine = object.__new__(flow.Flow)
            rows = {"n%d" % i: dict(task="n%d" % i) for i in range(new)}
            rows.update({"k%d" % i: dict(task="k%d" % i) for i in range(known)})
            wave = flow.Wave(self.root, {n: n for n in rows})
            wave.plan, wave.thread = rows, threading.Thread()
            wave.thread.start()
            wave.done.set()
            engine.open, engine.root, engine.error, engine.losses = [wave], self.root, None, []
            engine.known = {n for n in rows if n[0] == "k"}
            engine.lock, engine.accepted, engine.crediting, engine.spec, engine.bundle = threading.RLock(), set(), set(), 0, 0
            engine.account = lambda *a, **kw: None
            result = dict(accepted=[], refused=[], lost=[], failed={n: ["ValueError", "bad"] for n in failed})
            with patch.object(job, "reconcile_wave", return_value=result):
                engine.finish()
            return engine.error is not None
        self.assertTrue(stops(4, 0, ["n0", "n1"]))
        self.assertTrue(stops(4, 2, ["n0", "n1"]))
        self.assertFalse(stops(0, 6, ["k0", "k1", "k2"]))
        self.assertFalse(stops(3, 3, ["n0", "n1", "k0"]))       # three new tasks are too few
        self.assertFalse(stops(4, 2, ["n0", "k0", "k1"]))       # one new failure is not two


class Waiting(unittest.TestCase):
    def test_a_command_asks_for_the_lock_and_gets_it(self):
        import io
        import tempfile
        from contextlib import redirect_stderr
        with tempfile.TemporaryDirectory() as tmp, patch.object(manage, "POOL", Path(tmp)):
            asked = []

            def act():
                if len(asked) < 3:
                    raise BlockingIOError
                return "ran"

            def sleep(seconds):
                asked.append(manage.lock_wanted())
            with redirect_stderr(io.StringIO()):
                self.assertEqual(manage.when_free(act, sleep=sleep), "ran")
            self.assertEqual(asked, [True] * 3)
            self.assertFalse(manage.lock_wanted())
            ticks = iter(range(0, 100, 50))
            with redirect_stderr(io.StringIO()), self.assertRaises(BlockingIOError):
                manage.when_free(lambda: (_ for _ in ()).throw(BlockingIOError()), sleep=lambda s: None,
                                 clock=lambda: next(ticks), wait=10)
            self.assertFalse(manage.lock_wanted())


class Faults(Case):
    def test_credit_error_drains_and_raises(self):
        for kind in (job.VerifierUnreachable, flow.stow.CarriedConflict):
            with self.subTest(kind=kind):
                error = kind("halt")
                self.default = .08
                def credit(engine):
                    if engine.open:
                        raise error
                    return False

                with patch.object(flow.stow, "awaiting", return_value={"pending"}), \
                        patch.object(flow.Flow, "credit", credit), patch.object(flow, "FAULT_PATIENCE", 0), \
                        self.assertRaises(kind) as raised:
                    self.submit()
                self.assertIs(raised.exception, error)
                self.assertFalse(self.running)
                self.assertTrue((self.waves()[-1] / "checked").exists())

    def test_one_failed_read_of_the_state_or_the_stop_check_ends_nothing(self):
        for name in ("state", "yield_reason"):
            with self.subTest(name):
                self.tearDown_request()
                real, calls = getattr(self.hooks, name), []

                def flaky():
                    calls.append(1)
                    if len(calls) == 3:
                        raise FileNotFoundError("snapshot replaced")
                    return real()
                with patch.object(self.hooks, name, flaky):
                    self.assertEqual(self.submit()["accepted"], self.tasks)
                self.assertGreater(len(calls), 3)

    def tearDown_request(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_a_fault_that_persists_drains_and_resumes(self):
        def broken():
            if len(self.runs) >= 4:
                raise FileNotFoundError("gone")
        with patch.object(self.hooks, "yield_reason", broken), patch.object(flow, "FAULT_PATIENCE", .1):
            self.assertIsNone(self.submit())
        self.assertFalse(self.running)
        self.assertTrue(all((w / "checked").exists() for w in self.waves()))
        self.assertEqual(self.submit()["accepted"], self.tasks)

    def test_one_play_timeout_is_that_waves_failure_only(self):
        real, fired = self.play, []

        def play(what, names, folder, extra, halt=None):
            if what in ("general", "general_slots") and not fired and len(self.runs) >= 4 and len(names) >= 4:
                fired.append(sorted(names))
                raise subprocess.TimeoutExpired("ansible", 1)
            return real(what, names, folder, extra, halt)
        with patch.object(manage, "play", play), patch.object(flow, "REFUSAL_COOLDOWN", .3):
            out = self.submit()
        self.assertEqual((len(fired), out["accepted"]), (1, self.tasks))

    def test_play_timeouts_that_repeat_end_the_request(self):
        real, timeouts = self.play, []

        def play(what, names, folder, extra, halt=None):
            if what in ("general", "general_slots") and len(self.runs) >= 4:
                timeouts.append(1)
                raise subprocess.TimeoutExpired("ansible", 1)
            return real(what, names, folder, extra, halt)
        with patch.object(manage, "play", play), patch.object(flow, "FAULT_PATIENCE", .1), \
                patch.object(flow, "REFUSAL_COOLDOWN", .05), self.assertRaises(subprocess.TimeoutExpired):
            self.submit()
        self.assertGreaterEqual(len(timeouts), flow.WAVE_FAULTS)

    def test_one_audit_error_turns_the_boards_away_and_empty_waves_use_no_number(self):
        real, calls = self.audit, []

        def audit(names):
            calls.append(sorted(names))
            if len(calls) in (3, 4):
                if len(calls) == 3:
                    raise subprocess.TimeoutExpired("audit", 1)
                return self.root, []            # every board turned away
            return real(names)
        with patch.object(self, "audit", audit), patch.object(flow, "AUDIT_COOLDOWN", .05):
            self.assertEqual(self.submit()["accepted"], self.tasks)
        folders = sorted(self.folder.glob("wave-*"))
        self.assertEqual([f.name for f in folders], ["wave-%04d" % i for i in range(len(folders))])
        self.assertTrue(all((f / "plan").is_file() for f in folders))

    def test_no_more_than_the_limit_of_waves_is_in_flight(self):
        self.seconds = {t: .2 + .03 * i for i, t in enumerate(self.ids[1:])}
        peak, real = [], flow.Flow.start

        def start(engine, tasks, facts):
            out = real(engine, tasks, facts)
            peak.append(len(engine.open))
            return out
        with patch.object(flow.Flow, "start", start), patch.object(flow, "MAX_OPEN_SLOTS", 2), \
                patch.object(flow, "MIN_BATCH", 1):
            self.submit()
        self.assertEqual(max(peak), 2)

    def test_a_storage_shortage_waits_for_the_waves_in_flight(self):
        real, short, real_play, refused = job.reserved, [], self.play, threading.Event()

        def reserved(root, nbytes):
            if job._held and len(short) < 20:
                short.append(1)
                refused.set()
                raise ValueError("Controller storage low")
            return real(root, nbytes)

        def play(what, names, folder, extra, halt=None):
            # The first wave after the smoke task stays out until a second one has asked for storage, so the
            # two overlap whatever the host's load (#56). The smoke wave runs alone: nothing would ask.
            if what in ("general", "general_slots") and any(task == self.smoke for _, task, _, _, _ in self.runs):
                refused.wait(30)
            return real_play(what, names, folder, extra, halt)
        with patch.object(job, "reserved", reserved), patch.object(manage, "play", play):
            self.assertEqual(self.submit()["accepted"], self.tasks)
        self.assertTrue(short)

    def test_landed_receipts_give_their_storage_budget_back(self):
        self.seconds = {self.ids[10]: 1.0}
        low = []
        real = flow.Flow.land

        def land(engine):
            out = real(engine)
            for wave in engine.open:
                if wave.plan and wave.judged and wave.busy():
                    token_sizes = sorted(job._held.values())
                    low.append((job.write_budget({n: wave.tasks[n] for n in wave.busy()}, self.spec), token_sizes))
            return out
        with patch.object(flow.Flow, "land", land):
            self.submit()
        self.assertTrue(low)
        for left, held in low:
            self.assertIn(left, held)

    def test_a_changed_build_is_seen_before_the_next_wave(self):
        with patch.object(self.hooks, "stale",
                          lambda: "reviewed build changed" if len(self.waves()) >= 3 else None):
            self.assertIsNone(self.submit())
        self.assertEqual(len(self.waves()), 3)

    def test_a_claim_cannot_slip_between_the_filter_and_the_wave(self):
        real, got = job.reserved, []

        def reserved(root, nbytes):
            engine = self.engine
            thread = threading.Thread(target=lambda: got.append((engine.claim("b00"), "b00" in engine.busy())))
            if not got:
                thread.start()
                thread.join(.3)
                self.claimer = thread
            return real(root, nbytes)
        init = flow.Flow.__init__

        def keep(engine, *args, **kwargs):
            init(engine, *args, **kwargs)
            self.engine = engine
        with patch.object(flow.Flow, "__init__", keep), patch.object(job, "reserved", reserved):
            self.submit()
        self.claimer.join(5)
        self.assertEqual(got[0], (False, True))     # the claim waited, and found the board taken

    def test_a_hung_loopback_probe_holds_up_no_other_task_and_is_ended(self):
        ended = []

        def probe(names, facts, play):
            play("general", names, self.root, ())

        real = self.play

        def play(what, names, folder, extra, halt=None):
            if folder == self.root:
                ended.append(halt.wait(20) if halt else time.sleep(20))
                return []
            return real(what, names, folder, extra, halt)
        with patch.object(manage, "play", play), patch.object(job, "probe_loopback", probe), \
                patch.object(job, "network", side_effect=lambda spec, t: "loopback" if t["id"] == self.ids[-1]
                             else "none"), \
                patch.object(job, "loopback_verdict", return_value="due"), patch.object(flow, "PROBE_TIMEOUT", 1):
            started = time.monotonic()
            self.hooks.yield_reason = lambda: "a command wants the controller lock" if len(self.runs) >= 8 else None
            self.assertIsNone(self.submit())
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(ended, [True])
        self.assertGreaterEqual(len(self.runs), 8)


class Ssh(unittest.TestCase):
    def test_every_play_drops_a_silent_board_within_a_minute(self):
        import tempfile
        seen = {}

        def run(cmd, **kwargs):
            seen.update(kwargs["env"])
            raise OSError("stop here")
        with tempfile.TemporaryDirectory() as tmp, patch.object(manage, "roster", return_value={"a": {}}), \
                patch("subprocess.run", run), self.assertRaises(OSError):
            manage.play("general", ["a"], Path(tmp))
        self.assertIn("ServerAliveInterval=15", seen["ANSIBLE_SSH_EXTRA_ARGS"])
        self.assertIn("ServerAliveCountMax=20", seen["ANSIBLE_SSH_EXTRA_ARGS"])
        self.assertEqual(seen["ANSIBLE_SFTP_EXTRA_ARGS"], seen["ANSIBLE_SSH_EXTRA_ARGS"])


class Hold(Session):
    def test_the_hold_drains_and_keeps_the_next_pass_from_starting(self):
        real = self.play

        def play(what, names, folder, extra, halt=None):
            if len(self.runs) >= 6:
                self.held = True
            return real(what, names, folder, extra, halt)
        with patch.object(manage, "play", play):
            self.assertEqual(self.consume()["status"], "running")
        self.assertFalse(self.running)
        self.assertLess(len(self.runs), self.tasks)

    def test_ctrl_c_while_draining_removes_the_hold(self):
        import io
        from contextlib import redirect_stderr
        out = io.StringIO()

        def sleep(seconds):
            raise KeyboardInterrupt
        with patch.object(manage, "POOL", self.root), redirect_stderr(out), manage.exclusive("workload"), \
                self.assertRaises(SystemExit):
            manage.drain_pi(sleep=sleep)
        self.assertFalse((self.root / "pi-hold").exists())
        self.assertIn("removed", out.getvalue())

    def test_the_hold_is_in_status_and_logged_hourly(self):
        import io
        from contextlib import redirect_stdout
        import fleet_status
        out = io.StringIO()
        with patch.object(manage, "POOL", self.root), patch.object(manage, "HOLD_REPORTED", [None]), \
                redirect_stdout(out):
            self.assertIsNone(manage.pi_hold_age())
            (self.root / "pi-hold").touch()
            for now in (0, 100, 3599, 3600, 3700):
                manage.report_hold(clock=lambda: now)
            with patch.object(manage, "reconcile", return_value={}):
                manage.HOLD_REPORTED[0] = None
                manage.lane_pass(spool.ARM64)
        self.assertEqual(out.getvalue().count("resume-pi"), 3)
        source = Path(fleet_status.__file__).read_text()
        self.assertIn('out["pi_hold"]', source)

    def test_the_command_waits_for_the_lock_and_the_marker_stays(self):
        import io
        from contextlib import redirect_stderr
        with patch.object(manage, "POOL", self.root), redirect_stderr(io.StringIO()):
            with manage.exclusive("workload"):
                waits = []

                def sleep(seconds):
                    waits.append(manage.pi_held())
                    raise RuntimeError("enough")
                with self.assertRaises(RuntimeError):
                    manage.drain_pi(sleep=sleep)
            self.assertEqual(waits, [True])
            self.assertEqual(manage.drain_pi()["pi_dispatch"], "drained")
            with patch.object(manage, "reconcile", return_value={}), \
                    patch.object(spool, "consume", side_effect=AssertionError("held")):
                manage.lane_pass(spool.ARM64)
            manage.resume_pi()
            self.assertFalse(manage.pi_held())


class Chores(Session):
    def test_chores_clean_no_board_while_a_request_dispatches(self):
        calls = []
        other = spool.enqueue("policy", workload=NAME)
        other = spool.get(other["id"])
        session = spool.PiSession(self.live, "policy", spool.get(self.key))
        with patch.object(job, "release", side_effect=lambda *a, **k: calls.append(a) or 0), \
                patch.object(job, "pause", side_effect=lambda *a, **k: calls.append(a) or 0):
            other.update(status="running", attempts=1, soak=True)
            spool.save(other)
            (spool.path(other["id"]) / "stop").touch()
            session.chores(lambda: set(), lambda n: True, lambda n: None)
            self.assertEqual((calls, spool.get(other["id"])["status"]), ([], "running"))
            spool.apply_stops(job.ARM64)            # the pass between dispatches
        self.assertEqual(spool.get(other["id"])["status"], "interrupted")
        self.assertEqual(len(calls), 1)


def cut_off(folder, names, ok=3):
    """What Ansible's recap says of hosts whose session dropped (ok=0: before any step answered)."""
    (folder / "log").write_text("".join(
        "%s : ok=%d changed=1 unreachable=1 failed=0 skipped=0\n" % (n, ok) for n in names))


class Unreachable(Case):
    def setUp(self):
        super().setUp()
        p = patch.object(flow, "REFUSAL_COOLDOWN", .05)
        p.start()
        self.addCleanup(p.stop)

    def test_discounted_smoke_loss_retries_only_after_stop_and_tally_agrees(self):
        self.boards = self.boards[:1]
        def play(what, names, folder, extra, halt=None):
            if what in ("general", "general_slots") and not self.stopped:
                cut_off(folder, names)
                return []
            self.hooks.reason = "pause" if what in ("general", "general_slots") else None
            return self.play(what, names, folder, extra, halt)

        with patch.object(job, "OUTAGE_BOARDS", 1), patch.object(manage, "play", play):
            self.submit()
            self.assertEqual(len(self.runs), 1)
            self.assertTrue(self.log)
            self.assertFalse(job.tally(self.waves()[:1])[1][self.smoke])

    def test_no_unused_smoke_board_interrupts(self):
        self.boards = self.boards[:1]
        took, crash = self.crashing(self.smoke)
        with crash, self.assertRaises(job.BoardRefusals):
            self.submit()
        self.assertEqual(took, self.boards)

    def test_single_wave_bounds_absent_smoke_boards(self):
        self.boards = self.boards[:2]
        tried = []
        def absent(what, names, folder, extra):
            tried.extend(names)
            cut_off(folder, names, ok=0)
            return []

        with patch.object(manage, "play", absent):
            for _ in range(6):
                job.submit(self.hooks.state(), self.audit, FOLDER, NAME)
            with self.assertRaises(job.BoardRefusals):
                job.submit(self.hooks.state(), self.audit, FOLDER, NAME)
        self.assertEqual(tried, sorted(self.boards * 3))
        attempts, _, _, refusals, _ = job.tally(self.waves())
        self.assertFalse(attempts or refusals)

    def test_an_outage_charges_no_attempt_and_stops_the_tasks_before_reuse(self):
        real, down = self.play, []

        def play(what, names, folder, extra, halt=None):
            if what in ("general", "general_slots") and len(self.runs) >= 4 and len(names) >= 4 and not down:
                down.append(sorted(names))
                cut_off(folder, names)
                return []
            if what in ("general", "general_slots"):
                for name in down[0] if down else ():
                    if name in names:
                        assert any(w == "stop" and name in ns for w, ns in self.log), "reused unstopped"
            return real(what, names, folder, extra, halt)
        with patch.object(manage, "play", play):
            out = self.submit()
        self.assertEqual(out["accepted"], self.tasks)
        checked = [self.read(w / "checked") for w in self.waves()]
        self.assertEqual(sum(len(c["failed"]) for c in checked), 0)
        self.assertEqual(sorted(n for c in checked for n in c.get("unreachable", ())), down[0])

    def test_a_board_that_is_always_unreachable_gets_a_bounded_number_of_tasks(self):
        real, lost = self.play, []

        def play(what, names, folder, extra, halt=None):
            if what in ("general", "general_slots") and "b05" in names and json.loads((folder / "plan").read_bytes())["action"] \
                    != "cleanup":
                lost.append(1)
                out = real(what, [n for n in names if n != "b05"], folder, extra, halt)
                cut_off(folder, ["b05"])
                (folder / "b05.zip").unlink(missing_ok=True)
                return out
            return real(what, names, folder, extra, halt)
        self.default = .05
        with patch.object(manage, "play", play):
            self.assertEqual(self.submit()["accepted"], self.tasks)
        self.assertLessEqual(len(lost), flow.SILENT_LIMIT)

    def test_when_every_board_is_unreachable_the_request_ends(self):
        real = self.play

        def play(what, names, folder, extra, halt=None):
            if what in ("general", "general_slots"):
                cut_off(folder, names)
                return []
            return real(what, names, folder, extra, halt)
        with patch.object(manage, "play", play), self.assertRaises(job.BoardRefusals):
            self.submit()


    def crashing(self, task):
        """A play in which every board given task loses its session mid-play. Returns those boards."""
        real, took = self.play, []

        def play(what, names, folder, extra, halt=None):
            if what not in ("general", "general_slots"):
                return real(what, names, folder, extra, halt)
            plan = json.loads((folder / "plan").read_bytes())
            hit = [n for n in names if plan["action"] != "cleanup" and plan["assignments"][n]["task"] == task]
            took.extend(hit)
            self.dead |= set(hit)
            try:
                out = real(what, names, folder, extra, halt)
            finally:
                self.dead -= set(hit)
            if hit:
                cut_off(folder, hit)
            return out
        return took, patch.object(manage, "play", play)

    def engine(self):
        job.submit({}, self.audit, FOLDER, NAME, preempt=None, flow=self.hooks)
        spec, pin = job.approved(NAME)
        return flow.Flow(NAME, pin, spec, self.folder, job.bundle_path(NAME, spec), self.waves(), self.hooks,
                         self.audit, self.play)

    def test_boards_never_reached_cost_no_attempt_and_stop_no_wave(self):
        real, down = self.play, []

        def play(what, names, folder, extra, halt=None):
            if what in ("general", "general_slots") and len(names) >= 4 and not down:
                down.append(sorted(names))
                cut_off(folder, names, ok=0)
                return []
            return real(what, names, folder, extra, halt)
        with patch.object(manage, "play", play):
            out = self.submit()
        self.assertEqual((out["accepted"], out["failed_attempts"]), (self.tasks, 0))
        checked = [self.read(w / "checked") for w in self.waves()]
        self.assertEqual(sorted(n for c in checked for n in c.get("absent", ())), down[0])
        self.assertEqual([n for c in checked for n in c.get("unreachable", ())], [])

    def test_a_board_never_reached_is_dropped_after_three_tries_and_logged(self):
        real, tries = self.play, []

        def play(what, names, folder, extra, halt=None):
            if what in ("general", "general_slots") and "b05" in names and self.read(folder / "plan")["action"] != "cleanup":
                tries.append(1)
                out = real(what, names, folder, extra, halt)
                cut_off(folder, ["b05"], ok=0)
                return out
            return real(what, names, folder, extra, halt)
        self.default, self.dead = .05, {"b05"}          # no receipt ever comes from b05
        said = io.StringIO()
        with patch.object(manage, "play", play), contextlib.redirect_stdout(said), \
                patch.object(flow, "REFUSAL_COOLDOWN", 0):
            self.assertEqual(self.submit()["accepted"], self.tasks)
        self.assertEqual(len(tries), flow.SILENT_LIMIT)
        self.assertEqual(said.getvalue().count("Board dropped %s b05" % FOLDER), 1)

    def test_a_task_that_takes_down_its_board_is_closed_as_failed_after_three(self):
        task = self.ids[3]
        took, crash = self.crashing(task)
        with crash:
            out = self.submit()
        self.assertEqual((len(took), len(set(took))), (job.TASK_LOSSES, job.TASK_LOSSES))
        self.assertEqual(list(out["failed_tasks"]), [task])
        self.assertEqual(out["failed_tasks"][task][0], "BoardLost")
        self.assertEqual(out["accepted"], self.tasks - 1)
        self.assertEqual(self.engine().failed_tasks(), [task])      # the ledger alone says so

    def test_losses_in_a_wider_outage_count_against_no_task(self):
        real, down = self.play, []

        def play(what, names, folder, extra, halt=None):
            if what in ("general", "general_slots") and len(names) >= job.OUTAGE_BOARDS and not down:
                down.append(sorted(names))
                cut_off(folder, names)
                return []
            return real(what, names, folder, extra, halt)
        with patch.object(manage, "play", play), patch.object(job, "TASK_LOSSES", 1):
            out = self.submit()
        self.assertTrue(down)
        self.assertEqual(out["accepted"], self.tasks)
        self.assertFalse(out.get("failed_tasks"))

    def test_a_smoke_task_that_takes_down_boards_interrupts_the_request(self):
        took, crash = self.crashing(self.smoke)
        with crash, self.assertRaisesRegex(job.BoardRefusals, "smoke task was lost"):
            self.submit()
        self.assertEqual(len(set(took)), job.TASK_LOSSES)


class StopPlay(Case):
    def test_a_hung_board_does_not_discard_the_other_answers(self):
        def play(what, names, folder, extra):
            (folder / "log").write_text(
                "TASK [Stop] ***\nchanged: [b00]\nok: [b01]\nfatal: [b02]: FAILED! => {}\n"
                "fatal: [b03]: UNREACHABLE! => {}\n")
            raise subprocess.TimeoutExpired("ansible-playbook", 120)
        self.folder.mkdir(parents=True)
        self.assertEqual(job.stop_tasks(self.folder, ["b00", "b01", "b02", "b03", "b04"], play),
                         {"b00": 1, "b01": 0})
        self.assertEqual(os.environ["PYTHONUNBUFFERED"], "1")      # or the log is empty when the play is killed


class Later(Case):
    def test_no_loopback_verdict_is_final_while_a_probe_runs(self):
        answered, seen = threading.Event(), []

        def admission(facts, play, loop, pending, probe=None):
            if not seen:
                probe(["b00"])
            seen.append(answered.is_set())
            raise job.NoLoopbackBoard("canary failed")

        def probe(names, facts, play):
            time.sleep(.5)
            answered.set()
        with patch.object(job, "loopback_admission", admission), patch.object(job, "probe_loopback", probe), \
                patch.object(job, "network", return_value="loopback"), self.assertRaises(job.NoLoopbackBoard):
            self.submit()
        self.assertEqual((seen[0], seen[-1]), (False, True))    # final only once the probe had answered

    def test_no_loopback_verdict_is_final_while_a_board_waits_its_turn(self):
        (self.folder / "accepted").mkdir(parents=True)
        spec, pin = job.approved(NAME)
        for waiting in ("cooldown", "dirty"):
            engine = flow.Flow(NAME, pin, spec, self.folder, self.bundle, [], self.hooks, self.audit, self.play)
            if waiting == "cooldown":
                engine.cooldown["b00"] = float("inf")
            else:
                engine.dirty, engine.stop_silent = {"b00"}, lambda names: None
            verdicts = dict.fromkeys(self.boards, "fail")
            verdicts["b00"] = "due"
            with patch.object(job, "network", return_value="loopback"), \
                    patch.object(job, "loopback_admission", side_effect=job.NoLoopbackBoard("none")), \
                    patch.object(job, "loopback_verdict", lambda name, facts: verdicts[name]):
                self.assertFalse(engine.plan(set(), self.ids))
                self.assertEqual((engine.error, engine.cooling), (None, True), waiting)
                verdicts["b00"] = "fail"
                engine.plan(set(), self.ids)
                self.assertIsInstance(engine.error, job.NoLoopbackBoard, waiting)

    def test_a_wave_thread_that_cannot_start_frees_its_wave(self):
        real = threading.Thread.start

        def start(thread):
            if thread.name.startswith("wave-"):
                raise RuntimeError("can't start new thread")
            return real(thread)
        engines = []
        init = flow.Flow.__init__

        def keep(engine, *args, **kwargs):
            init(engine, *args, **kwargs)
            engines.append(engine)
        with patch.object(threading.Thread, "start", start), patch.object(flow.Flow, "__init__", keep), \
                patch.object(flow, "FAULT_PATIENCE", .1):
            self.assertIsNone(self.submit())
        self.assertEqual((engines[0].open, dict(job._held)), ([], {}))

    def test_a_probe_thread_that_cannot_start_frees_its_claims(self):
        engines = []
        init = flow.Flow.__init__

        def keep(engine, *args, **kwargs):
            init(engine, *args, **kwargs)
            engines.append(engine)
            with patch.object(threading.Thread, "start", side_effect=RuntimeError("no thread")), \
                    self.assertRaises(RuntimeError):
                engine.probe(["b00"], {})
            assert not engine.claimed and engine.probe_thread is None
        with patch.object(flow.Flow, "__init__", keep):
            self.submit()
        self.assertTrue(engines)

    def test_a_plan_that_cannot_be_written_does_not_block_the_next(self):
        real, broke = flow.atomic, []

        def atomic(path, data):
            if path.name == "plan" and len(self.runs) >= 4 and not broke:
                broke.append(path)
                raise OSError("disk")
            return real(path, data)
        with patch.object(flow, "atomic", atomic), patch.object(flow, "AUDIT_COOLDOWN", .05):
            self.assertEqual(self.submit()["accepted"], self.tasks)
        self.assertTrue(broke)

    def test_one_board_that_breaks_the_audit_holds_back_only_itself(self):
        real = self.audit

        def audit(names):
            if "b03" in names:
                raise subprocess.TimeoutExpired("audit", 1)
            return real(names)
        with patch.object(self, "audit", audit), patch.object(flow, "AUDIT_COOLDOWN", .05):
            self.assertEqual(self.submit()["accepted"], self.tasks)
        self.assertNotIn("b03", {r[0] for r in self.runs})
        self.assertGreater(len({r[0] for r in self.runs}), 8)


class FaultDrains(Session):
    def test_a_planning_fault_that_never_clears_ends_after_three_drains(self):
        with patch.object(flow.Flow, "plan", side_effect=OSError("never")), \
                patch.object(flow, "FAULT_PATIENCE", .05):
            for count in (1, 2):
                self.assertEqual(self.consume()["status"], "running")
                self.assertEqual(spool.get(self.key)["fault_drains"], count)
            with self.assertRaisesRegex(ValueError, "3 drains"):
                self.consume()
        self.assertEqual(spool.get(self.key)["status"], "interrupted")

    def test_an_accepted_receipt_resets_the_count(self):
        item = spool.get(self.key)
        item["fault_drains"] = 2
        spool.save(item)
        self.assertEqual(self.consume()["status"], "completed")
        self.assertNotIn("fault_drains", spool.get(self.key))


if __name__ == "__main__":
    unittest.main()
