"""A simulated x86 lane under a virtual clock, to measure slot throughput, and tests of the rules that keep short
tasks turning round. Nothing here reaches a host: every SSH session, probe and verification is a cost charged to
virtual time.

The costs are calibrated to what was measured on 2026-12-22 (launches about 2 s apart on one host, receipts
judged 1.7 s apart while each was discarded in its own session). Two hosts: x86-munin with 6 slots and
x86-gangleri with 5. Sessions to one host run one after another (x86_lane.host_sessions); hosts run side by
side. Every figure this prints is simulated.

    python3 -B provision/test_x86_pace.py rates [--big]     # print the simulated rates
"""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import general_job as job  # noqa: E402
import test_x86 as t86  # noqa: E402
import test_x86_bundle as base  # noqa: E402
import test_x86_lane as lane  # noqa: E402
import x86  # noqa: E402
import x86_book  # noqa: E402
import x86_hosts  # noqa: E402
import x86_lane  # noqa: E402
from test_general_job import NAME, dump  # noqa: E402

SESSION = 1.3       # one poll, fetch or discard session
PER_UNIT = 0.05     # each further unit handled inside one session
LAUNCH = 1.75       # one gated, detached launch
PROBE = 2.0         # one live probe
VERIFY = 0.25       # one receipt through the verifier
SETTLE = 0.25       # x86_lane.SESSION_SETTLE: the host lock is kept this long after a session
CPU = 1.0           # controller work of one step, when it is not measured
FIXED_DELAY = 15    # manage.lane_pass before x86_lane.pace
HOSTS = {"x86-munin": 6, "x86-gangleri": 5}


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.free = {}      # host -> when its session lock is next free

    def time(self):
        return self.now

    monotonic = perf_counter = time

    def sleep(self, seconds):
        self.now += seconds

    def session(self, host, seconds):
        start = max(self.now, self.free.get(host, 0))
        self.now = start + seconds
        self.free[host] = self.now + SETTLE


class Pool:
    """concurrent.futures.ThreadPoolExecutor in virtual time: every item starts when the map does and the map
    ends when the last item does. Items run one after another, so host locks are granted in item order."""
    clock = None

    def __init__(self, max_workers=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def map(self, fn, items):
        start = end = self.clock.now
        out = []
        for item in items:
            self.clock.now = start
            out.append(fn(item))
            end = max(end, self.clock.now)
        self.clock.now = end
        return out


class Timed(lane.Sim):
    def __init__(self, clock, seconds):
        super().__init__()
        self.clock, self.seconds = clock, seconds
        self.sessions = dict.fromkeys(("launch", "poll", "fetch", "discard", "sweep", "probe"), 0)
        self.inside = False
        self.ends = {}      # unit -> virtual time its task ends

    def tick(self):
        for unit, entry in list(self.units.items()):
            if entry["rc"] is None and self.clock.now >= self.ends[unit]:
                self.finish(unit, out=lane.receipt(entry["row"], wall=float(self.seconds)))

    def __call__(self, rec, argv, timeout=60, token=None, conf=None, detach=None):
        host = rec["name"]
        if token is not None:
            self.sessions["launch"] += 1
            self.clock.session(host, LAUNCH)
            self.ends[detach[0]] = self.clock.now + self.seconds
            return super().__call__(rec, argv, timeout, token, conf, detach)
        if not self.inside:
            sweep = getattr(x86_lane, "SWEEP", None)
            if sweep is not None and len(argv) > 4 and argv[4] == sweep:
                self.sessions["sweep"] += 1
                self.clock.session(host, SESSION + PER_UNIT * (len(argv) - 8))
                self.tick()
                self.inside = True
                try:
                    return super().__call__(rec, argv, timeout)
                finally:
                    self.inside = False
            self.sessions[argv[5]] += 1
            self.clock.session(host, SESSION)
        self.tick()
        return super().__call__(rec, argv, timeout)


class Paced(base.X86Staged):
    """Both x86 hosts admitted, one request of `count` tasks of `seconds` each."""
    seconds, count, closed = 12, 100, 0

    def setUp(self):
        super().setUp()
        spec = base.x86_shaped(tasks=4)
        spec["bundle"]["sha256"] = job.digest(self.bundle)
        spec["resources"].update(timeout_seconds=max(200, 2 * self.seconds), scratch_mib=64)
        proto = spec["tasks"][1]
        spec["tasks"] = [spec["tasks"][0]] + [dict(proto, id="t/%05d" % i) for i in range(self.count - 1)]
        spec["commands"] = {g: spec["commands"][g] for g in {t["group"] for t in spec["tasks"]}}
        self.spec = spec
        raw = dump(spec)
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(raw)
        job.REGISTRY[NAME] = self.pin = hashlib.sha256(raw).hexdigest()
        job.stage(NAME, self.bundle)
        for name, cap in HOSTS.items():
            x86_hosts.add(name, name.split("-")[1] + ".internal", "gbx86", "/k", cap, True, key=t86.key())
            x86_hosts.update(name, mem_budget=24576, max_tasks=cap)
            x86_book.set_headroom(name, 0)
        lane.x86_general.extract(NAME)
        self.digest = lane.x86_general.Route(NAME, job.approved(NAME)[0], wait=0).digest
        for name in HOSTS:
            x86.atomic(x86.base() / "managed" / (name + ".json"), json.dumps(dict(bundles=[self.digest])))
        for memo in (x86_lane.MEMO, x86_lane.FAILS, getattr(x86_lane, "EXPECT", {}),
                     getattr(x86_lane, "CLOSED", {})):
            memo.clear()
            self.addCleanup(memo.clear)
        self.clock = Clock()
        self.sim = Timed(self.clock, self.seconds)
        Pool.clock = self.clock

        def verify(*args, **kw):
            self.clock.now += VERIFY
            return 0

        fake = types.SimpleNamespace(futures=types.SimpleNamespace(ThreadPoolExecutor=Pool))
        for p in (patch.object(x86, "checks", return_value={}), patch.object(x86, "state", self.members),
                  patch.object(lane.spool.stow, "POOL", self.root), patch.object(job, "sandbox", verify),
                  patch.object(x86_lane, "time", self.clock), patch.object(x86_lane, "concurrent", fake)):
            p.start()
            self.addCleanup(p.stop)

    def row(self, host):
        self.sim.tick()
        units = [u for u in self.sim.running() if self.sim.units[u]["host"] == host]
        return dict(boot="b", available=20 << 20, kib=32 << 20, cpus=8, lane=dict(units=units), **lane.DISK)

    def members(self, now=None):
        records = {r["name"]: r for r in x86_hosts.records()}
        return {n: ("ready", records[n], self.row(n), {}) for n in HOSTS}

    def probe(self, rec):
        self.sim.sessions["probe"] += 1
        self.clock.session(rec["name"], PROBE)
        return self.row(rec["name"])

    def step(self):
        route = lane.REAL(NAME, job.approved(NAME)[0], "req-1", run=self.sim, probe=self.probe, wait=0,
                          sleep=self.clock.sleep, clock=self.clock.monotonic)
        return x86_lane.submit({}, None, "req-1", NAME, route=route)

    def delay(self):
        pace = getattr(x86_lane, "pace", None)
        return pace(FIXED_DELAY, clock=self.clock.monotonic) if pace else FIXED_DELAY

    def accepted(self):
        return len(list((self.root / "jobs" / "req-1" / "accepted").glob("*.zip")))

    def prefill(self):
        """`closed` tasks already accepted, in batches of eleven closed as x86_lane leaves them."""
        root = self.root / "jobs" / "req-1"
        self.step()
        while not self.accepted():
            self.clock.now += self.delay()
            self.step()
        first = json.loads((root / "wave-0000" / "plan").read_bytes())
        row = next(iter(first["assignments"].values()))
        receipt = next((root / "accepted").glob("*.zip"))
        names = ["%s.%d" % (h, i) for h, cap in HOSTS.items() for i in range(cap)]
        ids = [t["id"] for t in self.spec["tasks"]][1:]
        start = len(list(root.glob("wave-*/plan")))
        for n in range(0, self.closed, len(names)):
            folder = root / ("wave-%04d" % (start + n // len(names)))
            folder.mkdir()
            rows = {w: dict(row, name=w, task=t, key=job.key(t)) for w, t in zip(names, ids[n:n + len(names)])}
            keys = [r["key"] for r in rows.values()]
            for k in keys:
                os.link(receipt, root / "accepted" / (k + ".zip"))
            (folder / "plan").write_text(json.dumps(dict(first, assignments=rows)))
            (folder / "checked").write_text(json.dumps(dict(x86_lane.empty(), accepted=keys, verified=keys)))

    def rate(self, tasks, cpu=CPU, measured=False):
        """(tasks a minute, mean busy slots) over `tasks` accepted receipts, after the slots have filled.
        measured: charge each step the real processor time it took (a large request)."""
        if self.closed:
            self.prefill()
        warm = self.accepted() + 2 * sum(HOSTS.values())
        start = None
        for _ in range(100000):
            began = time.perf_counter()
            self.step()
            self.clock.now += time.perf_counter() - began if measured else cpu
            done = self.accepted()
            if start is None and done >= warm:
                start, first = self.clock.now, done
            elif start is not None and done >= first + tasks:
                rate = (done - first) / (self.clock.now - start) * 60
                return rate, rate * self.seconds / 60
            self.clock.now += self.delay()
        raise AssertionError("The simulated lane stopped completing tasks")


def rates(big):
    cases = [("12 s tasks", 12, 260, 0, 180), ("250 s tasks", 250, 120, 0, 66), ("900 s tasks", 900, 120, 0, 55)]
    if big:
        cases.append(("12 s tasks, 18,000 tasks nearly done", 12, 18000, 17700, 180))
    for label, seconds, count, closed, tasks in cases:
        case = type("Rate", (Paced,), dict(seconds=seconds, count=count, closed=closed,
                                           runTest=lambda self: None))()
        result = unittest.TestResult()

        def run(self, label=label, tasks=tasks, closed=closed, seconds=seconds):
            rate, busy = self.rate(tasks, measured=bool(closed))
            print("SIMULATED %-38s %6.2f tasks/min, %5.2f of %d slots busy, sessions %s" % (
                label, rate, busy, sum(HOSTS.values()), self.sim.sessions), flush=True)
        type(case).runTest = run
        case.run(result)
        for _, why in result.errors + result.failures:
            print(why)


class Rates(unittest.TestCase):
    """The simulated rate. Before this change the same simulator gave 10.0 tasks a minute for 12 s tasks, 2.12
    for 250 s and 0.68 for 900 s; the floors here sit below today's figures and well above those."""

    def measure(self, seconds, count, tasks, closed=0):
        out = []
        case = type("Rate", (Paced,), dict(seconds=seconds, count=count, closed=closed,
                                           runTest=lambda self: out.append(self.rate(tasks)[0])))()
        result = unittest.TestResult()
        case.run(result)
        self.assertEqual(result.errors + result.failures, [])
        return out[0]

    def test_short_tasks_keep_the_slots_turning(self):
        self.assertGreater(self.measure(12, 260, 180), 18.0)

    def test_long_tasks_are_not_slower(self):
        self.assertGreater(self.measure(250, 120, 66), 2.4)
        self.assertGreater(self.measure(900, 120, 55), 0.70)


class Timing(unittest.TestCase):
    def test_a_young_unit_is_looked_at_soon_and_an_old_one_at_the_old_interval(self):
        self.assertEqual(x86_lane.poll_gap(0, 200), x86_lane.POLL_MIN)
        self.assertEqual(x86_lane.poll_gap(40, 200), 8)
        self.assertEqual(x86_lane.poll_gap(10000, 3600), x86.POLL_SECONDS)
        self.assertEqual(x86_lane.poll_gap(10000, 7200), x86.LONG_POLL_SECONDS)

    def test_an_expected_run_time_moves_the_look_within_the_same_bounds(self):
        self.assertEqual(x86_lane.poll_gap(0, 200, 12), 0.9 * 12)
        self.assertEqual(x86_lane.poll_gap(0, 1800, 900), x86.POLL_SECONDS)
        self.assertEqual(x86_lane.poll_gap(11, 200, 12), x86_lane.POLL_MIN)      # Past it: back to age / 5.
        self.assertEqual(x86_lane.poll_gap(100, 200, 12), 20)
        with patch.dict(x86_lane.EXPECT, clear=True):
            for wall in (10, 12, 500, "12", -1, float("nan"), None):
                x86_lane.observe("w", wall)
            self.assertEqual(x86_lane.expected_seconds("w"), 12)
            self.assertIsNone(x86_lane.expected_seconds("other"))

    def test_the_lane_waits_until_the_first_unit_is_due_and_never_longer_than_before(self):
        def paced(dues, flying):
            memo = {u: dict(due=d) for u, d in dues.items()}
            with patch.object(x86_lane, "MEMO", memo), patch.object(x86_lane, "inflight",
                                                                    return_value=dict.fromkeys(flying)):
                return x86_lane.pace(15, clock=lambda: 1000.0)
        self.assertEqual(paced({}, []), 15)
        self.assertEqual(paced(dict(a=1005.0, b=1009.0), "ab"), 5)
        self.assertEqual(paced(dict(a=1100.0), "a"), 15)
        self.assertEqual(paced(dict(a=999.0), "a"), x86_lane.PACE_MIN)
        self.assertEqual(paced(dict(a=1001.0), []), 15)                          # Settled: not in flight.
        self.assertEqual(paced(dict(a=0.0), "a"), 15)                            # A stop still under way.
        self.assertEqual(paced(dict(a=1000.0 - x86_lane.PACE_STALE - 1), "a"), 15)   # Nobody is polling it.

    def test_only_the_x86_lane_takes_the_pace(self):
        import manage
        import spool
        with patch.object(manage.spool, "next_job", return_value={"id": "x"}), \
                patch.object(manage, "policy_released", return_value=True), \
                patch.object(manage, "policy", return_value="p"), patch.object(manage, "state", return_value={}), \
                patch.object(manage, "reconcile", return_value={}), patch.object(manage.spool, "consume"), \
                patch.object(manage, "exclusive", return_value=contextlib.nullcontext()), \
                patch.object(x86_lane, "pace", return_value=4.0) as pace:
            self.assertEqual(manage.lane_pass(spool.X86), 4.0)
            self.assertEqual(manage.lane_pass(spool.ARM64), 15)
        pace.assert_called_once_with(15)


class Local:
    """A route whose sessions run here, with the home folder of a made-up slot account."""

    def __init__(self, home):
        self.home, self.argv = home, []

    def run(self, rec, argv, stdin=b"", timeout=60):
        self.argv.append(argv)
        proc = subprocess.run([sys.executable, *argv[1:]], input=stdin, capture_output=True, timeout=timeout,
                              env=dict(os.environ, HOME=str(self.home)))
        return proc.returncode, proc.stdout


class Sweep(unittest.TestCase):
    """The batched session, run for real against the reviewed gate source."""

    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.home = Path(area.name)
        self.folder = self.home / ".local/lib/greybeard-x86/long"
        self.folder.mkdir(parents=True)
        self.folder.chmod(0o700)
        self.route = Local(self.home)

    def ended(self, unit, data, rc=0):
        (self.folder / (unit + ".out")).write_bytes(data)
        (self.folder / (unit + ".rc")).write_text("%d\n" % rc)

    def sweep(self, mode, units):
        return x86_lane.sweep(self.route, dict(name="x86-munin"), mode, units)

    def test_one_session_polls_and_fetches_every_unit_as_the_gate_does(self):
        self.ended("unit-a", b"PK\n\x00\xff" * 1000)
        self.ended("unit-b", b"", rc=70)
        found = self.sweep("poll", ["unit-a", "unit-b"])
        self.assertEqual(found["unit-a"], (dict(rc=0, size=5000, active=False), b"PK\n\x00\xff" * 1000))
        self.assertEqual(found["unit-b"], (dict(rc=70, size=0, active=False), b""))
        self.assertEqual(len(self.route.argv), 1)
        self.assertLess(len(x86.CLEAN_ENV + shlex.join(self.route.argv[0])), 100000)    # One ssh argument.

    def test_a_receipt_past_the_budget_is_left_for_its_own_session(self):
        self.ended("unit-a", b"a" * 30)
        self.ended("unit-b", b"b" * 30)
        with patch.object(x86_lane, "SWEEP_BYTES", 40):
            found = self.sweep("poll", ["unit-a", "unit-b"])
        self.assertEqual(found["unit-a"][1], b"a" * 30)
        self.assertEqual(found["unit-b"], (dict(rc=0, size=30, active=False), b""))

    def test_discard_removes_only_the_named_units(self):
        for unit in ("unit-a", "unit-b", "unit-c"):
            self.ended(unit, b"x")
        self.assertEqual(sorted(self.sweep("discard", ["unit-a", "unit-b"])), ["unit-a", "unit-b"])
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["unit-c.out", "unit-c.rc"])

    def test_a_name_the_gate_refuses_is_left_out_and_the_others_answer(self):
        self.ended("unit-a", b"x")
        self.assertEqual(sorted(self.sweep("poll", ["../etc", "unit-a"])), ["unit-a"])

    def test_a_failed_session_is_no_contact_and_a_bad_reply_is_no_answer(self):
        def ssh(rc, out):
            route = types.SimpleNamespace(run=lambda rec, argv, timeout=60: (rc, out))
            return x86_lane.sweep(route, {}, "poll", ["unit-a", "unit-b"])
        self.assertEqual(ssh(255, b""), dict.fromkeys(("unit-a", "unit-b"), x86_lane.BLIND))

        def down(rec, argv, timeout=60):
            raise subprocess.TimeoutExpired("ssh", timeout)
        self.assertEqual(x86_lane.sweep(types.SimpleNamespace(run=down), {}, "poll", ["unit-a"]),
                         {"unit-a": x86_lane.BLIND})
        self.assertEqual(ssh(1, b"Traceback"), {})
        good = json.dumps(dict(rc=0, size=1, active=False, unit="unit-a", n=1)).encode() + b"\nx"
        short = json.dumps(dict(rc=0, size=9, active=False, unit="unit-b", n=9)).encode() + b"\nxx"
        self.assertEqual(list(ssh(0, good + short)), ["unit-a"])
        other = json.dumps(dict(rc=0, size=0, active=False, unit="unit-z", n=0)).encode() + b"\n"
        self.assertEqual(ssh(0, other), {})


class Rules(lane.Lane):
    """The lane's rules with batched sessions, on the simulator of test_x86_lane."""

    def two_running(self):
        self.step()
        self.finish_task(0)
        self.step()
        self.assertEqual(len(self.sim.running()), 2)

    def test_a_unit_is_discarded_only_after_its_verdict_is_on_disk(self):
        self.two_running()
        self.finish_task(1)
        self.finish_task(2)
        real, seen = self.sim, []
        folder = self.root / "jobs" / self.folder

        def watching(rec, argv, timeout=60, token=None, conf=None, detach=None):
            if token is None and len(argv) > 5 and argv[5] == "discard":
                note = next(folder.glob("wave-*/*.detached"), None)
                seen.append([p for p in folder.glob("wave-*/*.detached")
                             if json.loads(p.read_bytes())["unit"] == argv[6]
                             and p.with_suffix(".result").is_file()] != [] and note is not None)
            return real(rec, argv, timeout, token, conf, detach)
        self.sim = lane.rewrap(real, watching)
        self.step()
        self.sim = real
        self.assertEqual(seen, [True, True])

    def test_a_silent_host_is_given_up_after_the_contact_budget_and_not_before(self):
        self.two_running()
        self.sim.down = True
        self.step()
        self.step(advance=x86.contact_budget(lane.LONG) - 200)
        self.assertEqual(len(x86_lane.inflight()), 2)
        with self.assertRaisesRegex(ValueError, "Whole wave failed"):       # Both lost: the old rules judge it.
            self.step(advance=400)
        self.assertEqual(x86_lane.inflight(), {})

    def test_a_launched_unit_is_due_early_and_a_drain_looks_at_once(self):
        self.two_running()
        memo = [x86_lane.MEMO[u] for u in self.sim.running()]
        self.assertTrue(all(m["fresh"] and m["due"] <= self.now[0] + x86.POLL_SECONDS for m in memo))
        self.finish_task(2)
        self.assertEqual(x86_lane.drain(self.folder, NAME, route=self.route()), 1)

    def test_closed_batches_read_once_and_judged_as_general_job_does(self):
        self.two_running()
        self.finish_task(1, out=b"not a receipt")
        self.finish_task(2)
        self.step()
        folder = self.root / "jobs" / self.folder
        waves = x86_lane.wave_folders(folder)
        self.assertEqual(waves, sorted(q.parent for q in folder.glob("wave-*/plan")))
        self.assertEqual(x86_lane.judged(waves, x86_lane.batch_results),
                         job.judged(waves, x86_lane.batch_results))
        closed = next(w for w in waves if (w / "checked").exists())
        kept = x86_lane.closed_batch(closed)
        with patch.object(job, "read", side_effect=AssertionError("read again")):
            self.assertIs(x86_lane.closed_batch(closed)[0], kept[0])
        self.assertFalse(kept[3])
        (closed / "x.preempted").write_text("{}")
        os.utime(closed, ns=(1, 1))      # A coarse file clock must not hide the change from this test.
        self.assertTrue(x86_lane.closed_batch(closed)[3])


if __name__ == "__main__":
    if sys.argv[1:2] == ["rates"]:
        rates("--big" in sys.argv)
    else:
        unittest.main()
