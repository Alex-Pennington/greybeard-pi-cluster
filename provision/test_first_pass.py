"""Offline tests for a first pass that interrupts a soak (Alex, 2026-12-22): a primary of a workload with no
completed pass cuts the soak's wave short on the Pi lane, and on the x86 lane takes only the soak units whose room
it can use. The boards and hosts are simulated; general_stop.py and the worker run as real local processes."""
import copy
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

import general_job as job
import manage
import spool
import x86
import x86_general
import x86_lane
import test_soak
import test_x86_backfill as backfill
from test_general_job import NAME, dump
from test_x86_lane import Sim

HERE = Path(__file__).resolve().parent
OTHER = "mars-suite/first"


class PiSoak(test_soak.Soaks):
    """A soak of NAME whose third wave holds two tasks, and OTHER, a workload with no completed pass. Boards in
    `slow` run until a stop reaches them; boards in `dead` answer nothing."""

    def setUp(self):
        super().setUp()
        spec = job.approved(NAME)[0]
        self.other_pin = self.register(OTHER, copy.deepcopy(spec))
        self.slow, self.dead, self.busy, self.log = set(), set(), {}, []
        self.marked = []
        self.on_wave = lambda: None
        self.lock = threading.Condition()
        for p in (patch.object(manage, "play", self.boards), patch.object(job, "PREEMPT_POLL", .01),
                  patch.object(job, "PREEMPT_SWEEP", .01), patch.object(job, "PREEMPT_DRAIN", .3)):
            p.start()
            self.addCleanup(p.stop)

    def register(self, name, spec):
        spec.update(project=name.split("/")[0], job_name=name.split("/")[1])
        raw = dump(spec)
        (self.root / "workloads" / name).mkdir(parents=True, exist_ok=True)
        (self.root / "workloads" / name / "job.yaml").write_bytes(raw)
        job.REGISTRY[name] = hashlib.sha256(raw).hexdigest()
        job.stage(name, self.bundle)
        return job.REGISTRY[name]

    def boards(self, what, names, folder, extra=(), halt=None):
        if what == "general_stop":
            self.marked.append(bool(list(folder.parent.glob("wave-*/preempted"))))
            with self.lock:
                self.log.append(("stop", sorted(names)))
                out = {n: int(self.busy.pop(n, None) is not None) for n in names if n not in self.dead}
                self.lock.notify_all()
            return out
        plan = json.loads((folder / "plan").read_bytes())
        if plan["action"] == "cleanup":
            self.log.append(("cleanup", sorted(names)))
            return [n for n in names if n not in self.busy and n not in self.dead]
        ticket = plan["ticket"]
        self.log.append(("wave", {n: r["task"] for n, r in plan["assignments"].items()}, ticket))
        slow = set(names) & self.slow
        quick = dict(plan, assignments={n: r for n, r in plan["assignments"].items() if n not in slow})
        (folder / "quick").mkdir()
        (folder / "quick" / "plan").write_text(json.dumps(quick))
        self.fake_play(what, sorted(quick["assignments"]), folder / "quick", extra)
        for receipt in (folder / "quick").glob("*.zip"):
            receipt.rename(folder / receipt.name)
        if slow:
            self.busy.update(dict.fromkeys(slow, ticket))
            self.on_wave()
            deadline = time.monotonic() + 10
            with self.lock:
                while set(self.busy) & slow and not (halt and halt.is_set()):
                    if time.monotonic() > deadline:
                        raise AssertionError("the wave was never cut short")
                    self.lock.wait(.01)
            self.halted = bool(halt and halt.is_set())
        return names

    def soaking(self):
        """The soak, one wave before the first one with two boards (its smoke and its first task are done)."""
        self.finish_primary()
        self.approve(self.entry())
        self.big = self.register_big()
        self.consume()
        return next(k for k in spool.ids() if spool.get(k).get("soak"))

    def register_big(self):
        return None

    def folder(self, key):
        return self.root / "jobs" / (key + "-1")

    def cut(self, key):
        """Run the soak to a wave whose board is slow, and queue OTHER while it runs."""
        self.first = None

        def arrive():
            if self.first is None:
                self.first = spool.enqueue("policy", workload=OTHER)["id"]
        self.on_wave = arrive
        self.slow = set("abcdefgh")
        self.log.clear()
        self.consume()
        self.slow = set()
        return self.first

    def stops(self):
        return [names for kind, names, *_ in self.log if kind == "stop"]


class Interrupts(PiSoak):
    def test_a_first_pass_cuts_the_wave_short_and_the_soak_resumes_only_what_was_interrupted(self):
        key = self.soaking()
        before = {p.stem for p in (self.folder(key) / "accepted").glob("*.zip")}
        first = self.cut(key)
        self.assertTrue(self.stops())
        self.assertEqual(self.marked, [True] * len(self.marked))    # the mark was on disk before each stop
        self.assertEqual(self.busy, {})
        self.assertFalse(self.halted)                       # the play ended by itself once its task was stopped
        folder = sorted(self.folder(key).glob("wave-*"))[-1]
        done = job.read(folder / "checked")
        self.assertEqual((len(done["lost"]), done["failed"], done["refused"]), (1, {}, []))
        self.assertEqual(job.read(folder / "preempted")["by"], first)
        self.assertEqual(job.read(folder / "preempted")["unconfirmed"], [])
        self.assertEqual(spool.get(key)["status"], "running")
        self.assertEqual(job.judged([folder]), [])          # nothing for the systemic stop to count
        cut = json.loads((folder / "plan").read_bytes())["assignments"]
        self.log.clear()
        self.consume()                                      # the very next pass is the first pass's
        ticket = job.sha(str(self.root / "jobs" / (first + "-1")).encode())[:32]
        self.assertEqual([e[2] for e in self.log if e[0] == "wave"], [ticket])
        self.assertTrue(spool.get(key)["paused"])
        self.run_until(first)
        self.log.clear()
        self.run_until(key)
        ran = [t for e in self.log if e[0] == "wave" for t in e[1].values()]
        self.assertEqual(spool.get(key)["attempts"], 1)     # the same request, the same attempt
        for row in cut.values():
            self.assertEqual(ran.count(row["task"]), 1)
        self.assertEqual(len(ran), 3 - len(before))         # the verified receipts were kept
        self.assertEqual(json.loads((spool.path(key) / "result").read_bytes())["failed_attempts"], 0)

    def test_a_primary_with_a_completed_pass_waits_for_the_wave_boundary(self):
        key = self.soaking()
        self.slow = set("abcdefgh")

        def arrive():
            spool.enqueue("policy", workload=NAME)
            threading.Timer(.3, self.end_wave).start()
        self.on_wave = arrive
        self.log.clear()
        self.consume()
        self.assertEqual(self.stops(), [])
        self.assertFalse(list(self.folder(key).glob("wave-*/preempted")))

    def end_wave(self):
        with self.lock:
            self.busy.clear()
            self.lock.notify_all()

    def test_an_unreachable_board_does_not_hold_the_first_pass_and_is_stopped_when_it_answers(self):
        key = self.soaking()
        self.dead = set("abcdefgh")
        first = self.cut(key)
        self.assertTrue(self.halted)                        # the local play was ended after the drain time
        folder = sorted(self.folder(key).glob("wave-*"))[-1]
        self.assertEqual(job.read(folder / "preempted")["unconfirmed"], sorted(self.busy))
        self.assertEqual(len(job.read(folder / "checked")["lost"]), 1)
        self.consume()                                      # the first pass goes on; the board still runs the task
        self.assertTrue(self.busy)
        self.dead = set()
        with patch.object(job, "PAUSE_RETRY_SECONDS", 0):
            self.consume()
        self.assertEqual(self.busy, {})
        self.assertEqual(job.read(folder / "preempted")["unconfirmed"], [])
        self.assertEqual(spool.get(first)["status"], "running")

    def test_the_soaks_own_next_wave_stops_what_a_board_still_ran(self):
        key = self.soaking()
        self.dead = set("abcdefgh")
        first = self.cut(key)
        self.dead -= set(self.busy)
        spool.save(dict(spool.get(first), status="interrupted", failure="operator stop"))
        self.dead = set()
        self.consume()
        self.assertEqual(self.busy, {})

    def test_a_restart_in_the_middle_of_a_preemption(self):
        key = self.soaking()

        def killed(what, names, folder, extra=(), halt=None):
            if what == "general":
                self.busy.update(dict.fromkeys(names, "x"))
                (folder / "preempted").write_text(json.dumps(dict(utc=0, by="r", unconfirmed=sorted(names))))
                raise SystemExit("the manager was killed")
            return {}
        with patch.object(manage, "play", killed), self.assertRaises(SystemExit):
            self.consume()
        first = spool.enqueue("policy", workload=OTHER)["id"]
        with patch.object(job, "RUN_ID", "the next manager"):
            self.consume()
            self.assertEqual(self.busy, {})
            self.run_until(first)
            self.run_until(key)
        folder = sorted(self.folder(key).glob("wave-*/preempted"))[0].parent
        self.assertEqual((len(job.read(folder / "checked")["lost"]), job.read(folder / "checked")["failed"]), (1, {}))

    def orphaned(self, workload):
        self.soaking()

        def killed(what, names, folder, extra=(), halt=None):
            self.busy.update(dict.fromkeys(names, "x"))
            raise SystemExit("the manager was killed")
        with patch.object(manage, "play", killed), self.assertRaises(SystemExit):
            self.consume()
        spool.enqueue("policy", workload=workload)
        self.log.clear()
        with patch.object(job, "RUN_ID", "the next manager"):
            self.consume()

    def test_a_first_pass_stops_the_tasks_a_restart_cut_loose(self):
        self.orphaned(OTHER)
        self.assertEqual(self.busy, {})

    def test_a_primary_with_a_pass_leaves_the_tasks_a_restart_cut_loose(self):
        self.orphaned(NAME)
        self.assertTrue(self.busy)
        self.assertEqual(self.stops(), [])

    def test_a_check_that_fails_stops_nothing(self):
        key = self.soaking()
        self.slow = set("abcdefgh")
        self.on_wave = lambda: threading.Timer(.2, self.end_wave).start()
        self.log.clear()
        with patch.object(spool, "first_pass_waiting", side_effect=OSError("disk")):
            self.consume()
        self.assertEqual(self.stops(), [])
        self.assertFalse(list(self.folder(key).glob("wave-*/preempted")))


class Reconciled(PiSoak):
    """What an interrupted wave's receipts come to: two boards, no request around them."""

    def wave(self, preempted, content):
        spec, _ = job.approved(NAME)
        root = self.root / "jobs" / "w"
        folder = root / "wave-0000"
        folder.mkdir(parents=True)
        (root / "accepted").mkdir()
        rows = {n: job.assignment(n, t, spec, dict(boot="b")) for n, t in zip("ab", spec["tasks"][1:])}
        (folder / "plan").write_text(json.dumps(dict(assignments=rows, run=job.RUN_ID, artifact=spec["bundle"]["sha256"],
                                                     action="reserve", ticket="t")))
        if preempted:
            (folder / "preempted").write_text(json.dumps(dict(utc=0, by="r", unconfirmed=[])))
        content(folder)
        return job.reconcile_wave(root, folder, spec, job.bundle_path(NAME, spec))

    def torn(self, folder):
        self.fake_play("general", ["a", "b"], folder, ())
        whole = (folder / "a.zip").read_bytes()
        (folder / "a.zip").write_bytes(whole[:len(whole) // 2])

    def test_a_receipt_cut_off_in_transit_is_lost_and_a_whole_one_is_accepted(self):
        result = self.wave(True, self.torn)
        self.assertEqual((result["lost"], len(result["accepted"]), result["failed"]), (["a"], 1, {}))

    def test_a_torn_receipt_of_an_ordinary_wave_still_fails(self):
        self.assertEqual(list(self.wave(False, self.torn)["failed"]), ["a"])

    def test_a_whole_receipt_that_says_failure_is_still_a_failure(self):
        def failing(folder):
            with zipfile.ZipFile(folder / "a.zip", "w") as z:
                z.writestr("metrics.json", json.dumps(dict(failure="ValueError", reason="Timeout")))
        result = self.wave(True, failing)
        self.assertEqual((list(result["failed"]), result["lost"]), (["a"], ["b"]))


    def test_two_failures_in_a_wave_cut_short_do_not_end_the_soak(self):
        spec, _ = job.approved(NAME)
        by_id = {t["id"] for t in spec["tasks"]}

        def dispatch(preempted):
            def run(folder, plan):
                self.assertGreater(len(plan), 1)
                for name in plan:
                    with zipfile.ZipFile(folder / (name + ".zip"), "w") as z:
                        z.writestr("metrics.json", json.dumps(dict(failure="ValueError")))
                if preempted:
                    (folder / "preempted").write_text(json.dumps(dict(utc=0, by="r", unconfirmed=[])))
            root = self.root / "jobs" / ("v%d" % preempted)
            (root / "accepted").mkdir(parents=True)
            return job.wave(spec, root, job.bundle_path(NAME, spec), [], {"one", "two"}, dict.fromkeys(by_id, 0),
                            {t: set() for t in by_id}, True, {n: f for n, (_, f) in self.state.items()}, self.audit,
                            run, frozenset(), job.ARM64)
        self.assertIsNone(dispatch(True))
        with self.assertRaisesRegex(ValueError, "Whole wave failed"):
            dispatch(False)


class FirstPass(PiSoak):
    def test_the_one_rule(self):
        key = spool.enqueue("policy", workload=OTHER)["id"]
        self.assertTrue(spool.first_pass(spool.get(key)))
        self.assertEqual(spool.first_pass_waiting(spool.ARM64), key)
        self.assertIsNone(spool.first_pass_waiting(spool.X86))
        done = spool.enqueue("policy", workload=OTHER)["id"]
        spool.save(dict(spool.get(done), status="completed", failed_tasks=1))
        (spool.path(done) / "result").write_text(json.dumps(dict(manifest=self.other_pin)))
        self.assertTrue(spool.first_pass(spool.get(key)))           # completed with failed tasks: not a pass
        spool.save({k: v for k, v in spool.get(done).items() if k != "failed_tasks"})
        self.assertFalse(spool.first_pass(spool.get(key)))
        (spool.path(done) / "result").write_text(json.dumps(dict(manifest="f" * 64)))
        self.assertTrue(spool.first_pass(spool.get(key)))           # a pass at another pin
        spool.save(dict(spool.get(done), soak=True))
        (spool.path(done) / "result").write_text(json.dumps(dict(manifest=self.other_pin)))
        self.assertTrue(spool.first_pass(spool.get(key)))           # a soak pass is not the workload's pass
        self.assertFalse(spool.first_pass(dict(spool.get(key), manifest="f" * 64)))     # will be refused
        self.assertFalse(spool.first_pass(dict(spool.get(key), soak=True)))
        self.assertFalse(spool.first_pass(dict(spool.get(key), runner=None)))
        (spool.path(key) / "stop").write_text("")
        self.assertIsNone(spool.first_pass_waiting(spool.ARM64))

    def test_a_soak_starts_on_exactly_that_rule(self):
        key = self.finish_primary()
        jobs = [spool.get(k) for k in spool.ids()]
        self.assertIsNone(spool.soak_decision("policy", self.entry(), jobs)[1])
        with patch.object(spool, "completed_primaries", return_value=[]):
            self.assertIn("awaiting", spool.soak_decision("policy", self.entry(), jobs)[1])
            self.assertTrue(spool.first_pass(spool.get(key)))


for _case in (PiSoak, Interrupts, Reconciled, FirstPass):
    for _name in dir(test_soak.Soaks):
        if _name.startswith("test"):
            setattr(_case, _name, None)      # The base's own tests run in test_soak.


HARNESS = '''
import time as _t
def health():
    return dict(flags="throttled=0x0", power=None, utc=_t.time(), temp=50000, available=10**6, swap=0, carrier=1)
def healthy(point, tolerate=False):
    return True
work = Path(sys.argv[9]) / ("gb-general-" + sys.argv[2]) / "tmp"
try:
    work.mkdir(parents=True)
    shutil.copy(sys.argv[8], work.parent / "bundle.zip")
    row = dict(samples=[], bundle=hashlib.sha256((work.parent / "bundle.zip").read_bytes()).hexdigest())
    try:
        execute(work, json.loads(sys.argv[6]), row)
    except Exception as error:
        row.update(failure=type(error).__name__, reason=str(error))
    pack(work, row, 1 << 20)
finally:
    print("unwound", flush=True)
'''
TASK = '''
import os, signal, subprocess, sys, time
kind = sys.argv[1]
if kind == "quick":
    sys.exit(0)
if kind == "away":
    subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
open(os.environ["HOME"] + "/up", "w").close()
time.sleep(60)
'''


class Stop(unittest.TestCase):
    """general_stop.py against general_worker.execute and pack, as real processes started with general.yml's argv."""
    token = "0123456789abcdef" * 2

    def setUp(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        with zipfile.ZipFile(self.root / "b.zip", "w") as z:
            z.writestr("task.py", TASK)
        self.slot = self.root / ("gb-general-" + self.token)

    def worker(self, kind, token=None, before=""):
        source = (HERE / "power_window.py").read_text() + "\n" + (HERE / "general_worker.py").read_text().split(
            'if __name__ == "__main__":')[0] + before + HARNESS
        spec = dict(argv=["/usr/bin/python3", "-I", "task.py", kind], exit_codes=[0], limits=dict(
            peak_ram_mib=640, scratch_mib=10, timeout_seconds=60, output_mib=1, min_available_mib=1))
        proc = subprocess.Popen([sys.executable, "-I", "-B", "-", "run", token or self.token, "board", "boot", "artifact",
                                 json.dumps(spec), "pad", str(self.root / "b.zip"), str(self.root)],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        proc.stdin.write(source)
        proc.stdin.close()
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        return proc

    def up(self):
        deadline = time.monotonic() + 15
        while not list(self.root.glob("*/tmp/scratch/up")):
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.02)

    def stop(self, token=None):
        done = subprocess.run([sys.executable, "-I", "-B", "-", token or self.token], capture_output=True, text=True,
                              input=(HERE / "general_stop.py").read_text(), timeout=40)
        return done.returncode, json.loads(done.stdout)

    def left(self):
        found = subprocess.run(["pgrep", "-f", "task.py (slow|away)|time.sleep.60"], capture_output=True, text=True)
        mine = []
        for pid in found.stdout.split():
            try:
                if str(self.root) in os.readlink("/proc/%s/cwd" % pid):
                    mine.append(pid)
            except OSError:
                pass
        return mine

    def test_a_running_task_is_stopped_with_no_receipt_and_nothing_left(self):
        for kind in ("slow", "away"):       # away: a grandchild in a session of its own
            with self.subTest(kind):
                proc = self.worker(kind)
                self.up()
                self.assertTrue(self.left())
                self.assertEqual(self.stop(), (0, dict(stopped=1, left=0)))
                self.assertEqual(proc.wait(5), -signal.SIGINT)
                self.assertIn("unwound", proc.stdout.read())        # it unwound: it was not killed
                self.assertEqual(self.left(), [])
                self.assertFalse((self.slot / "receipt.zip").exists())
                __import__("shutil").rmtree(self.slot)

    def test_a_worker_that_ignores_the_signal_is_killed_with_its_task(self):
        proc = self.worker("slow", before="\nsignal.signal(signal.SIGINT, signal.SIG_IGN)\n")
        self.up()
        self.assertEqual(self.stop(), (0, dict(stopped=1, left=0)))
        self.assertEqual(proc.wait(5), -signal.SIGKILL)
        self.assertEqual(self.left(), [])
        self.assertFalse((self.slot / "receipt.zip").exists())

    def test_an_orphaned_task_with_no_worker_is_found_by_its_folder(self):
        proc = self.worker("slow")
        self.up()
        proc.kill()
        proc.wait()
        self.assertTrue(self.left())
        self.assertEqual(self.stop(), (0, dict(stopped=1, left=0)))
        self.assertEqual(self.left(), [])

    def test_a_finished_receipt_and_another_requests_task_are_not_touched(self):
        self.assertEqual(self.worker("quick").wait(15), 0)
        receipt = (self.slot / "receipt.zip").read_bytes()
        other = "f" * 32
        proc = self.worker("slow", token=other)
        self.up()
        self.assertEqual(self.stop(), (0, dict(stopped=0, left=0)))
        self.assertIsNone(proc.poll())
        self.assertEqual((self.slot / "receipt.zip").read_bytes(), receipt)
        self.assertEqual(self.stop(other)[1]["stopped"], 1)

    def test_a_halted_play_ends_the_local_process_group(self):
        halt = threading.Event()
        threading.Timer(.3, halt.set).start()
        began = time.monotonic()
        with open(os.devnull, "wb") as log:
            child = manage.halted_run(["/bin/sh", "-c", "sleep 60 & sleep 60"], dict(os.environ), log, 30, halt)
        self.assertLess(time.monotonic() - began, 15)
        self.assertNotEqual(child.returncode, 0)
        with self.assertRaises(ProcessLookupError):     # a killed child is a zombie until init reaps it
            while time.monotonic() - began < 30:
                os.killpg(child.pid, 0)
                time.sleep(.05)

    def test_the_stop_play_and_script_are_pinned_and_the_worker_digest_does_not_include_them(self):
        self.assertTrue({"general_stop.py", "general_stop.yml"} <= set(job.CODE))
        self.assertEqual(job.WORKER, ("general.yml", "general_worker.py", "power_window.py", "worker_health.py"))


class Hosts(Sim):
    """The relay publishes a stopped unit's status (143) and no receipt. `deaf` hosts lose the stop."""
    deaf = False
    used = None         # MiB each unit really uses; None: its declared peak

    def __call__(self, rec, argv, timeout=60, token=None, conf=None, detach=None, stdin=b""):
        if stdin:
            if self.used == "unreadable":
                return 1, b""
            return 0, json.dumps({u: (self.used if self.used is not None else
                                      self.units[u]["row"]["limits"]["peak_ram_mib"]) << 10 for u in argv[4:]}).encode()
        if argv[:2] == ["/usr/bin/systemctl", "--user"]:
            self.stopped.append(argv[-1])
            unit = self.units.get(argv[-1])
            if unit and unit["rc"] is None and not self.deaf:
                unit.update(rc=143, out=b"", active=False)
            return 0, b""
        return super().__call__(rec, argv, timeout, token, conf, detach)


class X86FirstPass(backfill.BigPrimary):
    """BigPrimary's host (24 GiB, 4 slots): the soak's 4,000 MiB units beside a primary with tasks of 16,000 and
    20,000 MiB, and no completed pass of the primary unless the test records one."""

    def setUp(self):
        super().setUp()
        self.sim = Hosts()

    def soak_fills(self):
        """The soak alone, its smoke done, all four of its tasks out."""
        self.tick()
        self.finish(backfill.SOAK)
        self.tick()
        self.assertEqual(self.tasks_of(backfill.SOAK), sorted(self.soak_tasks[1:]))

    def age(self, **ages):
        """Give the soak's units a start time by task number: s1=500 started 500 s ago."""
        for unit, entry in x86_lane.inflight().items():
            index = self.soak_tasks.index(self.sim.task_of(unit)) if unit in self.sim.units else None
            if "s%s" % index in ages:
                entry["started"] = time.time() - ages["s%s" % index]
                x86.atomic(x86_lane.inflight_dir() / (unit + ".json"), json.dumps(entry))

    def results(self):
        (soak,) = self.soaks()
        root = self.root / "jobs" / (soak["id"] + "-1")
        return soak, root, x86_lane.ledger(sorted(p.parent for p in root.glob("wave-*/plan")))

    def test_only_the_units_whose_room_it_needs_are_stopped_least_work_first(self):
        self.soak_fills()
        self.age(s1=900, s2=50, s3=700, s4=300)
        self.primary()
        self.tick()                                     # the smoke needs one slot: one unit goes
        self.assertEqual([self.sim_task(u) for u in self.sim.stopped], [self.soak_tasks[2]])
        self.assertEqual(self.tasks_of(backfill.SOAK), sorted(self.soak_tasks[i] for i in (1, 3, 4)))
        self.tick()
        self.assertEqual(self.tasks_of(NAME), [self.ids[0]])
        self.tick()                                     # while the smoke runs, no later task takes anything
        self.assertEqual(len(self.sim.stopped), 1)
        self.finish(NAME)
        self.tick()                                     # A or B: B (20,000) needs two of the three, A one
        soak, root, (attempts, _, _, refusals, _, flying, _) = self.results()
        self.assertEqual((sum(attempts.values()), sum(refusals.values())), (1, 0))      # the smoke only
        self.assertEqual(soak["status"], "running")
        self.assertTrue(self.tasks_of(backfill.SOAK))   # the rest go on

    def sim_task(self, unit):
        return next(self.sim.tasks[i] for i, u in enumerate(self.sim.started) if u == unit)

    def test_the_whole_life_the_primary_gets_through_and_the_soak_finishes_the_same_pass(self):
        self.soak_fills()
        key = self.primary()
        for _ in range(12):
            self.tick()
            self.finish(NAME)
            if spool.get(key)["status"] == "completed":
                break
        self.assertEqual(spool.get(key)["status"], "completed")
        stops = len(self.sim.stopped)
        self.assertLessEqual(stops, 4)                  # no unit is relaunched into the room and stopped again
        for _ in range(8):
            self.finish(backfill.SOAK)
            self.tick()
            if self.soaks()[0]["status"] == "completed":
                break
        soak = self.soaks()[0]
        self.assertEqual((soak["status"], soak["attempts"], soak.get("failed_tasks")), ("completed", 1, None))
        self.assertEqual(json.loads((spool.path(soak["id"]) / "result").read_bytes())["failed_attempts"], 0)

    def test_a_primary_with_a_completed_pass_stops_nothing(self):
        self.passed()
        self.soak_fills()
        self.primary()
        for _ in range(3):
            self.tick()
        self.assertEqual(self.sim.stopped, [])

    def test_a_unit_that_ended_by_itself_keeps_its_receipt(self):
        self.soak_fills()
        self.primary()
        real = x86_lane.stopped

        def ends_first(route, rec, note, row):
            self.sim.finish(note["unit"])
            return real(route, rec, note, row)
        with patch.object(x86_lane, "stopped", ends_first):
            self.tick()
        self.assertEqual(self.sim.stopped, [])
        _, root, (attempts, *_) = self.results()
        self.assertEqual(len(list(root.glob("accepted/*.zip"))), 2)
        self.assertEqual(sum(attempts.values()), 2)

    def test_a_stop_that_does_not_land_is_repeated_even_after_a_restart_and_picks_no_second_unit(self):
        self.soak_fills()
        self.primary()
        self.sim.deaf = True
        self.tick()
        self.assertEqual(len(set(self.sim.stopped)), 1)
        self.age(**{"s%d" % self.soak_tasks.index(self.sim_task(self.sim.stopped[0])): 5000})   # now the dearest
        x86_lane.MEMO.clear()                           # a new manager
        self.tick()
        self.assertEqual(len(set(self.sim.stopped)), 1)
        self.assertGreater(len(self.sim.stopped), 1)
        self.sim.deaf = False
        self.tick()
        self.tick()
        self.assertEqual(self.tasks_of(NAME), [self.ids[0]])
        self.assertEqual(len(set(self.sim.stopped)), 1)

    def test_nothing_is_stopped_when_the_memory_it_frees_is_not_enough(self):
        self.soak_fills()
        self.primary()
        for used in (100, "unreadable"):
            with self.subTest(used):
                self.sim.used, self.available = used, x86_lane.x86_hosts.HOST_FLOOR_MIB << 10
                self.tick()
                self.assertEqual(self.sim.stopped, [])

    def test_nothing_is_stopped_on_a_host_that_fails_its_live_checks(self):
        self.soak_fills()
        self.primary()
        self.foreign = ["someone-elses-unit"]
        self.tick()
        self.assertEqual(self.sim.stopped, [])

    def test_the_host_is_probed_again_once_the_unit_has_ended(self):
        self.soak_fills()
        self.primary()
        with patch.object(x86_lane, "reprobe") as probe:
            self.tick()
        self.assertIn({backfill.HOST}, [c.args[1] for c in probe.call_args_list])

    def test_only_soak_units_and_only_on_a_host_with_the_bundle(self):
        self.soak_fills()
        soak, _, _ = self.results()
        request = soak["id"] + "-1"
        want = dict(peak_ram_mib=448, scratch_mib=64, output_mib=8, timeout_seconds=200, network="none", now=True, tried=[])
        self.assertEqual(x86_lane.preempt("r-1", NAME, [want], {"another-soak"}), [])
        rec, row = self.members()[backfill.HOST][1:3]
        route = self.route()
        route.load_running()
        self.assertEqual(x86_lane.standing(route, rec, row, {"another-soak"})["units"], [])
        self.assertEqual(len(x86_lane.standing(route, rec, row, {request})["units"]), 4)
        x86.atomic(x86.base() / "managed" / (backfill.HOST + ".json"), json.dumps(dict(bundles=["0" * 64])))
        self.assertEqual(x86_lane.preempt("r-1", NAME, [want], {request}), [])
        self.assertEqual(self.sim.stopped, [])

    def test_it_works_with_backfill_off(self):
        self.soak_fills()
        self.nominate(x86_backfill=False)
        self.primary()
        self.tick()
        self.assertEqual(len(self.sim.stopped), 1)
        self.assertTrue(self.soaks()[0]["paused"])
        self.tick()
        self.assertEqual(self.tasks_of(NAME), [self.ids[0]])

    def test_the_verdict_of_an_interrupted_unit_is_never_a_failure_or_a_refusal(self):
        self.soak_fills()
        soak, root, _ = self.results()
        folder = sorted(root.glob("wave-*"))[-1]
        plan = job.read(folder / "plan")
        spec, _ = job.approved(backfill.SOAK)
        for worker, refused, torn in zip(sorted(plan["assignments"]), (True, False, False), (False, True, False)):
            (folder / (worker + ".preempted")).write_text("{}")
            if torn:
                (folder / (worker + ".zip")).write_bytes(b"half a receipt")
            x86_lane.finish(root, folder, spec, self.bundle, worker, plan["assignments"][worker], "x", refused)
            self.assertEqual(job.read(folder / (worker + ".result")), dict(x86_lane.empty(), lost=[worker]))

    def test_an_interrupted_batch_is_not_a_whole_failed_one(self):
        folder = self.root / "b"
        folder.mkdir()
        rows = {f"worker.{i}": dict(task=str(i), key=str(i)) for i in range(job.FAIL_WINDOW)}
        (folder / "plan").write_text(json.dumps(dict(assignments=rows)))
        verdict = dict(x86_lane.empty(), failed={w: ["ValueError", ""] for w in rows})
        (folder / "checked").write_text(json.dumps(verdict))
        self.assertTrue(x86_lane.whole_failed([folder]))
        (folder / "c.preempted").write_text("{}")
        self.assertFalse(x86_lane.whole_failed([folder]))


for _name in [n for n in dir(backfill.BigPrimary) if n.startswith("test")]:
    setattr(X86FirstPass, _name, None)


class Choose(unittest.TestCase):
    def host(self, units, **over):
        rows = [dict(unit=n, worker="x86-h.%d" % i, peak=p, disk=d, work=w, used=p) for i, (n, p, d, w) in enumerate(units)]
        return dict(dict(budget=0, live=100000, available=100000, disk=0, held=0, slots=set(), loopback=False, units=rows), **over)

    def want(self, peak, **over):
        return dict(dict(peak_ram_mib=peak, scratch_mib=5, output_mib=5, network="none", timeout_seconds=10, now=True,
                         tried=[], min_available_mib=1), **over)

    def pick(self, wants, **hosts):
        return x86_lane.choose(wants, hosts)

    def test_the_least_work_is_lost_and_no_unit_more_than_needed(self):
        units = [("a", 100, 10, 50), ("b", 400, 10, 60), ("c", 400, 10, 900)]
        self.assertEqual(self.pick([self.want(400)], h=self.host(units)), [("h", "b")])     # a alone is not enough
        self.assertEqual(self.pick([self.want(400)], h=self.host(units), i=self.host([("d", 400, 10, 5)])), [("i", "d")])

    def test_nothing_goes_for_a_task_that_cannot_be_placed(self):
        units = [("a", 400, 10, 50)]
        self.assertEqual(self.pick([self.want(401)], h=self.host(units)), [])
        self.assertEqual(self.pick([self.want(400, scratch_mib=6)], h=self.host(units)), [])
        self.assertEqual(self.pick([self.want(400, network="loopback")], h=self.host(units)), [])
        self.assertEqual(self.pick([self.want(400, network="loopback")], h=self.host(units, loopback=True)), [("h", "a")])
        self.assertEqual(self.pick([self.want(400, tried=["x86-h.0"])], h=self.host(units)), [])
        self.assertEqual(self.pick([self.want(400, now=False)], h=self.host(units)), [])
        self.assertEqual(self.pick([self.want(400)], h=self.host(units, held=1)), [])
        self.assertEqual(self.pick([self.want(400, min_available_mib=401)], h=self.host(units, available=0)), [])
        self.assertEqual(self.pick([self.want(400)], h=self.host(units, live=-1)), [])

    def test_a_task_that_fits_already_stops_nothing_and_takes_its_room(self):
        free = dict(budget=400, disk=10, slots={"x86-h.7"})
        units = [("a", 400, 10, 50)]
        self.assertEqual(self.pick([self.want(400)], h=self.host(units, **free)), [])
        self.assertEqual(self.pick([self.want(400)] * 2, h=self.host(units, **free)), [("h", "a")])
        self.assertEqual(self.pick([self.want(400)] * 3, h=self.host(units, **free)), [("h", "a")])
        roomy = dict(free, disk=1000, slots={"x86-h.6", "x86-h.7"})
        self.assertEqual(self.pick([self.want(400)] * 2, h=self.host(units, **roomy)), [("h", "a")])


if __name__ == "__main__":
    unittest.main()
