"""Offline tests for continuous dispatch on the x86 lane (x86_lane.py): free slots refill as tasks finish, the
x86 lock is held only for a short step, a stop drains, a restart recovers, and the probe vouches for the lane's
own units. The host is a simulator behind LaneRoute.run: it starts units, answers the gate's poll, fetch and
discard sessions and finishes a unit when the test says so."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import general_job as job  # noqa: E402
import spool  # noqa: E402
import test_x86 as t86  # noqa: E402
import test_x86_bundle as base  # noqa: E402
import x86  # noqa: E402
import x86_book  # noqa: E402
import x86_general  # noqa: E402
import x86_hosts  # noqa: E402
import x86_lane  # noqa: E402
import x86_probe  # noqa: E402
from test_general_job import NAME, dump  # noqa: E402

DISK = dict(scratch_kib=100 << 20, scratch_total_kib=200 << 20)
LONG = 7200
REAL_REMOTE = x86.remote
REAL = x86_lane.LaneRoute       # Tests patch x86_lane.LaneRoute: a route built here must be the real one.


def own(peak, scratch, seconds):
    return dict(peak_ram_mib=peak, timeout_seconds=seconds, scratch_mib=scratch)


def receipt(row, **changes):
    metrics = dict(name=row["name"], boot=row["boot"], task=row["task"], key=row["key"], argv=row["argv"],
                   bundle=row["bundle"], arch="x86_64", exit=0, affinity=[0], rss_kib=1000, wall=2.0, polls=3,
                   output_bytes=10, tolerate_power=False, samples=[base.SAMPLE, base.SAMPLE], landlock_abi=6,
                   scope="signal")
    metrics.update(changes)
    path = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))) / "r.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("attempt/exit", "0\n")
        z.writestr("metrics.json", json.dumps(metrics))
    data = path.read_bytes()
    path.unlink()
    path.parent.rmdir()
    return data


class Sim:
    """The hosts, as LaneRoute.run sees them."""

    def __init__(self):
        self.units, self.started, self.stopped, self.log, self.tasks = {}, [], [], [], []
        self.down = False           # Every session fails: the host is unreachable.
        self.start_reply = None     # A fixed reply to a start (a refusal), or None for the gate's own.

    def __call__(self, rec, argv, timeout=60, token=None, conf=None, detach=None):
        if token is not None:
            if self.start_reply is not None:
                return self.start_reply
            if self.down:
                raise OSError("unreachable")
            unit = detach[0]
            self.units[unit] = dict(row=json.loads(argv[-1]), rc=None, out=b"", host=rec["name"], active=True)
            self.started.append(unit)
            self.tasks.append(self.units[unit]["row"]["task"])
            return 0, json.dumps(dict(detached=unit)).encode() + b"\n"
        if argv[:2] == ["/usr/bin/systemctl", "--user"]:
            self.stopped.append(argv[-1])
            self.units.pop(argv[-1], None)
            return 0, b""
        if self.down:
            raise OSError("unreachable")
        if argv[4] == x86_lane.SWEEP:
            return self.sweep(rec, argv, timeout)
        mode, unit = argv[5], argv[6]
        self.log.append((mode, unit))
        entry = self.units.get(unit)
        if mode == "poll":
            if entry is None:
                return 0, json.dumps(dict(rc=None, size=None, active=False)).encode()
            return 0, json.dumps(dict(rc=entry["rc"], size=len(entry["out"]) if entry["rc"] is not None else None,
                                      active=entry["active"])).encode()
        if mode == "fetch":
            return 0, entry["out"]
        self.units.pop(unit, None)       # discard
        return 0, b""

    def sweep(self, rec, argv, timeout, via=None):
        """One session for several units (x86_lane.SWEEP), answered as the single sessions it stands for, so a
        subclass that fails or counts those sees the same calls."""
        mode, left, out = argv[6], int(argv[7]), b""
        for unit in argv[8:]:
            def one(what):
                code, data = (via or self)(rec, [*argv[:4], argv[5], what, unit, unit], timeout=timeout)
                if code != 0:
                    raise OSError("refused")
                return data
            try:
                head, data = dict(rc=None, size=None, active=False), b""
                if mode == "discard":
                    one("discard")
                else:
                    head = json.loads(one("poll"))
                    if head["rc"] is not None and head["size"] and head["size"] <= left:
                        data = one("fetch")
                        left -= len(data)
            except (OSError, ValueError, KeyError):
                continue
            out += json.dumps(dict(head, unit=unit, n=len(data))).encode() + b"\n" + data
        return 0, out

    def finish(self, unit, rc=0, out=None):
        entry = self.units[unit]
        entry["rc"] = rc
        entry["out"] = receipt(entry["row"]) if out is None else out
        entry["active"] = False

    def running(self):
        return sorted(u for u, e in self.units.items() if e["rc"] is None)

    def task_of(self, unit):
        return self.units[unit]["row"]["task"]


class Lane(base.X86Staged):
    """One host (cap 2, 24 GiB budget, 20 GiB free) and a request of four tasks: the smoke task, one long
    task and two short ones."""

    cap = 2
    folder = "req-1"

    def register(self):
        spec = base.x86_shaped(tasks=4)
        spec["bundle"]["sha256"] = job.digest(self.bundle)
        spec["resources"].update(timeout_seconds=LONG, scratch_mib=64)
        spec["tasks"][1]["resources"] = own(448, 64, LONG)
        self.spec = spec
        raw = dump(spec)
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(raw)
        job.REGISTRY[NAME] = self.pin = __import__("hashlib").sha256(raw).hexdigest()
        job.stage(NAME, self.bundle)

    def setUp(self):
        super().setUp()
        self.register()
        x86_hosts.add("x86-munin", "munin.internal", "gbx86", "/k", 4, True, key=t86.key())
        x86_hosts.update("x86-munin", mem_budget=24576, max_tasks=self.cap)
        x86_book.set_headroom("x86-munin", 0)   # These tests count the budget itself; test_x86_headroom counts the headroom.
        x86_general.extract(NAME)
        x86_lane.MEMO.clear()
        x86_lane.FAILS.clear()
        self.addCleanup(x86_lane.MEMO.clear)
        self.addCleanup(x86_lane.FAILS.clear)
        self.sim, self.now, self.available = Sim(), [0.0], 20 << 20
        self.ids = [t["id"] for t in self.spec["tasks"]]
        self.digest = x86_general.Route(NAME, job.approved(NAME)[0], wait=0).digest
        x86.atomic(x86.base() / "managed" / "x86-munin.json", json.dumps(dict(bundles=[self.digest])))
        self.foreign = []
        for p in (patch.object(x86, "checks", return_value={}), patch.object(x86, "state", self.members),
                  patch.object(spool.stow, "POOL", self.root)):
            p.start()
            self.addCleanup(p.stop)

    def row(self):
        return dict(boot="b", available=self.available, kib=32 << 20, cpus=8, **DISK,
                    lane=dict(units=self.sim.running() + self.foreign))

    def members(self, now=None):
        return {"x86-munin": ("ready", x86_hosts.records()[0], self.row(), {})}

    def route(self, name=NAME, folder=None, **kw):
        route = REAL(name, job.approved(name)[0], folder or self.folder, run=self.sim,
                                   probe=lambda rec: self.row(), wait=0, sleep=lambda s: None,
                                   clock=lambda: self.now[0], **kw)
        return route

    def step(self, folder=None, advance=100):
        self.now[0] += advance
        return x86_lane.submit({}, None, folder or self.folder, NAME, route=self.route(folder=folder))

    def tasks_running(self):
        return sorted(self.sim.task_of(u) for u in self.sim.running())

    def finish_task(self, index, **kw):
        unit = next(u for u in self.sim.running() if self.sim.task_of(u) == self.ids[index])
        self.sim.finish(unit, **kw)
        return unit

    def accepted(self):
        return sorted(p.stem for p in (self.root / "jobs" / self.folder / "accepted").glob("*.zip"))

    def batches(self):
        return sorted((self.root / "jobs" / self.folder).glob("wave-*/plan"))


class Continuous(Lane):
    def test_the_smoke_task_runs_alone_and_nothing_else_starts_until_it_qualifies(self):
        self.step()
        self.assertEqual(self.tasks_running(), [self.ids[0]])
        self.step()
        self.step()
        self.assertEqual(self.tasks_running(), [self.ids[0]])          # Still the smoke task: nothing joins it.
        self.finish_task(0)
        self.step()
        self.assertEqual(len(self.tasks_running()), 2)
        self.assertEqual(len(self.accepted()), 1)

    def test_a_short_task_finishing_starts_a_new_one_while_the_long_one_runs(self):
        self.step()
        self.finish_task(0)
        self.step()
        self.assertEqual(self.tasks_running(), sorted([self.ids[1], self.ids[2]]))   # Longest first, then manifest.
        self.finish_task(2)
        self.step()
        self.assertEqual(self.tasks_running(), sorted([self.ids[1], self.ids[3]]))   # The long task never stopped.
        self.assertEqual(len(self.accepted()), 2)
        self.assertEqual(self.sim.stopped, [])
        self.finish_task(3)
        self.step()
        self.assertEqual(self.tasks_running(), [self.ids[1]])
        self.assertEqual(len(self.accepted()), 3)

    def test_the_request_completes_when_the_last_task_is_accepted(self):
        self.step()
        self.finish_task(0)
        self.step()
        self.finish_task(2)
        self.step()
        self.finish_task(3)
        self.finish_task(1)
        summary = self.step()
        self.assertEqual((summary["accepted"], summary["tasks"]), (4, 4))
        self.assertEqual(x86_lane.inflight(), {})
        self.assertEqual(x86_book.reservations("x86-munin"), 0)

    def test_the_x86_lock_is_not_held_between_steps(self):
        self.step()
        with x86.exclusive():       # BlockingIOError if the lane still held it.
            pass
        self.finish_task(0)
        self.step()
        with x86.exclusive():
            pass

    def test_a_step_that_only_polls_never_asks_for_the_x86_lock(self):
        self.step()
        self.finish_task(0)
        self.step()
        with x86.exclusive():       # An operator command holds the lock: polls and receipts still go on.
            self.finish_task(2)
            self.now[0] += 100
            route = self.route()
            route.wait = 0
            x86_lane.submit({}, None, self.folder, NAME, route=route)
        self.assertEqual(len(self.accepted()), 2)       # Smoke and the short task were accepted without the lock.
        self.assertEqual(self.tasks_running(), [self.ids[1]])   # Nothing new started under the held lock.

    def test_each_batch_leaves_the_old_shape_of_checked_once_whole(self):
        self.step()
        self.finish_task(0)
        self.step()
        first, second = (p.parent for p in self.batches())
        checked = json.loads((first / "checked").read_bytes())
        self.assertEqual((len(checked["verified"]), len(checked["accepted"]), checked["failed"]), (1, 1, {}))
        self.assertEqual(set(checked), {"accepted", "verified", "failed", "lost", "refused", "peaks", "tolerated"})
        self.assertFalse((second / "checked").exists())     # Its slots still run.
        self.finish_task(2)
        self.finish_task(1)
        self.step()
        self.assertTrue((second / "checked").exists())

    def test_a_unit_is_polled_no_more_often_than_its_interval(self):
        self.step()
        polls = lambda: len([e for e in self.sim.log if e[0] == "poll"])
        self.step(advance=1)
        before = polls()
        self.step(advance=1)
        self.assertEqual(polls(), before)       # The memo outlives the Route that made it.
        self.step(advance=x86.LONG_POLL_SECONDS)       # The smoke task is over an hour: it polls every minute.
        self.assertEqual(polls(), before + 1)

    def test_a_host_that_stays_silent_loses_the_unit_after_the_contact_budget_not_before(self):
        self.step()
        self.sim.down = True
        self.step(advance=60)
        self.assertEqual(self.tasks_running(), [self.ids[0]])
        self.step(advance=x86.CONTACT_MIN_SECONDS - 120)
        self.assertEqual(len(x86_lane.inflight()), 1)             # Not yet.
        self.step(advance=200)
        self.assertEqual(x86_lane.inflight(), {})
        result = json.loads(next((self.root / "jobs" / self.folder).glob("wave-0000/*.result")).read_bytes())
        self.assertEqual(sorted(result["failed"]), ["x86-munin.0"])    # A failed attempt: contact was lost.

    def test_a_unit_seen_running_that_vanishes_is_lost_after_two_minutes_and_charged(self):
        self.step()
        unit = self.sim.running()[0]
        self.step(advance=60)                                     # Seen active.
        self.sim.units[unit]["active"] = False                    # Inactive and no result.
        self.step(advance=60)
        self.assertIn(unit, x86_lane.inflight())
        self.step(advance=x86.GONE_SECONDS)
        self.assertNotIn(unit, x86_lane.inflight())
        batches = [p.parent for p in self.batches()]
        self.assertEqual(x86_lane.ledger(batches[:1])[0][self.ids[0]], 1)

    def test_a_refused_start_costs_no_attempt_and_leaves_no_unit_behind(self):
        self.sim.start_reply = (x86.REFUSED, b"")
        self.step()
        self.assertEqual(x86_lane.inflight(), {})
        batch = next(p.parent for p in self.batches())
        self.assertEqual(json.loads((batch / "checked").read_bytes())["refused"], ["x86-munin.0"])
        self.assertFalse(list(batch.glob("*.detached")))

    def test_a_start_that_fails_to_connect_is_lost_and_leaves_no_record(self):
        self.sim.down = True
        self.step()
        self.assertEqual(x86_lane.inflight(), {})
        batch = next(p.parent for p in self.batches())
        self.assertFalse(list(batch.glob("*.detached")))
        self.assertEqual(json.loads((batch / "checked").read_bytes())["lost"] + list(
            json.loads((batch / "checked").read_bytes())["failed"]), ["x86-munin.0"])

    def test_the_unit_is_recorded_before_it_is_launched(self):
        seen = []
        real = self.sim.__call__

        def spy(rec, argv, timeout=60, token=None, conf=None, detach=None):
            if token is not None:
                seen.append(sorted(x86_lane.inflight()))
            return real(rec, argv, timeout, token, conf, detach)
        self.sim = spy
        spy.units, spy.started, spy.stopped, spy.log = {}, [], [], []
        spy.running = lambda: []
        self.step()
        self.assertEqual(len(seen[0]), 1)       # The entry already existed when the launch ran.


class Vouching(Lane):
    cap = 4

    def start_smoke(self):
        self.step()
        self.finish_task(0)
        self.step()

    def test_a_probe_during_a_run_does_not_hold_the_host(self):
        self.start_smoke()
        self.assertEqual(len(self.sim.running()), 3)
        self.assertEqual(self.row()["lane"]["units"], sorted(x86_lane.inflight()))   # The probe names what was launched.
        self.assertTrue(x86_lane.vouched("x86-munin", self.row()))
        self.assertEqual(self.members()["x86-munin"][0], "ready")

    def test_a_foreign_unit_still_holds_the_host(self):
        self.start_smoke()
        self.foreign = ["greybeard-x86-slot-gdeadbeef0000-munin-0-aaaaaa"]
        self.assertFalse(x86_lane.vouched("x86-munin", self.row()))
        route = self.route()
        _, admitted = route.audit(["x86-munin.3"], {"x86-munin.3": self.ids[3]})
        route.close()
        self.assertEqual(admitted, set())

    def test_a_unit_of_another_host_is_not_vouched_here(self):
        self.start_smoke()
        row = dict(lane=dict(units=["greybeard-x86-slot-g123456789abc-gangleri-0-bbbbbb"]))
        self.assertFalse(x86_lane.vouched("x86-munin", row))
        self.assertTrue(x86_lane.vouched("x86-munin", dict()))          # An old probe reports none.
        self.assertFalse(x86_lane.vouched("x86-munin", dict(lane=7)))   # Garbage never vouches.

    def test_only_the_units_launched_on_this_host_vouch_for_it(self):
        self.start_smoke()
        unit = "greybeard-x86-slot-g123456789abc-gangleri-0-bbbbbb"
        x86.atomic(x86_lane.inflight_dir() / (unit + ".json"), json.dumps(dict(
            unit=unit, host="x86-gangleri", worker="x86-gangleri.0", folder="f", request="r", peak=1, disk=1, started=1.0)))
        self.assertFalse(x86_lane.vouched("x86-munin", dict(lane=dict(units=[unit]))))
        self.assertTrue(x86_lane.vouched("x86-gangleri", dict(lane=dict(units=[unit]))))

    def audit(self, workers, available=None):
        if available:
            self.available = available
        route = self.route()
        try:
            return route.audit(workers, {w: self.ids[3] for w in workers})[1]
        finally:
            route.close()

    def test_the_slot_cap_counts_the_slots_the_running_units_hold(self):
        self.start_smoke()                  # Three units run on a host of four slots.
        self.assertEqual(self.audit(["x86-munin.3", "x86-munin.4"]), set())
        self.assertEqual(self.audit(["x86-munin.3"]), {"x86-munin.3"})

    def test_the_audit_reserves_the_running_peaks_and_the_new_ones_together(self):
        self.start_smoke()
        self.assertEqual(x86_book.reservations("x86-munin"), 448 * 3)
        self.assertEqual(self.audit(["x86-munin.3"]), {"x86-munin.3"})
        self.assertEqual(x86_book.reservations("x86-munin"), 448 * 4)

    def test_the_audit_refuses_tasks_the_live_memory_cannot_hold(self):
        self.start_smoke()
        self.assertEqual(self.audit(["x86-munin.3"], available=(4 << 20) + 400 * 1024), set())     # 400 MiB free: 448 does not fit.
        self.assertEqual(self.audit(["x86-munin.3"], available=(4 << 20) + 448 * 1024), {"x86-munin.3"})

    def test_the_audit_refuses_tasks_the_live_disk_cannot_hold(self):
        self.start_smoke()
        reserve = max(x86_general.DISK_RESERVE_MIB, (DISK["scratch_total_kib"] >> 10) // 10)
        held = 3 * (64 + 1)                 # The three running units' scratch and output.
        for free, admitted in ((reserve + held + 64, set()), (reserve + held + 65, {"x86-munin.3"})):
            with self.subTest(free):
                route = self.route()
                route.probe = lambda rec, free=free: dict(self.row(), scratch_kib=free << 10)
                try:
                    self.assertEqual(route.audit(["x86-munin.3"], {"x86-munin.3": self.ids[3]})[1], admitted)
                finally:
                    route.close()

    def test_the_lanes_own_units_are_admitted_for_the_next_tasks(self):
        self.start_smoke()
        route = self.route()
        _, admitted = route.audit(["x86-munin.3"], {"x86-munin.3": self.ids[3]})
        route.close()
        self.assertEqual(admitted, {"x86-munin.3"})

    def test_a_malformed_ledger_entry_is_ignored(self):
        self.start_smoke()
        (x86_lane.inflight_dir() / "junk.json").write_text("{not json")
        (x86_lane.inflight_dir() / "short.json").write_text(json.dumps(dict(unit="x")))
        self.assertEqual(len(x86_lane.inflight()), 3)


class Memory(Lane):
    cap = 6

    def start_smoke(self):
        self.step()
        self.finish_task(0)

    def test_running_tasks_come_off_the_free_budget(self):
        self.step()
        route = self.route()
        route.load_running()
        rec = x86_hosts.records()[0]
        budget, tasks, free, disk = route.free(rec, self.row())
        self.assertEqual((budget, tasks), (24576, 6))
        self.assertEqual(free, 16384)                         # The live free memory (20 GiB less the floor) is the cap.
        self.available = 30 << 20
        self.assertEqual(route.free(rec, self.row())[2], 24576 - 448)    # The budget less the smoke task's peak.
        self.assertEqual(disk, 81920 - 64 - 1)                # Scratch 64 plus its output allowance 1.

    def test_bookings_and_running_tasks_both_count(self):
        self.available = 30 << 20
        self.step()
        x86.atomic(x86.base() / "snapshots" / "x86-munin.json", json.dumps(dict(self.row(), now=time.time())))
        x86_book.book("x86-munin", 10000, 600, "an-agent")
        route = self.route()
        route.load_running()
        self.assertEqual(route.free(x86_hosts.records()[0], self.row())[2], 24576 - 448 - 10000)

    def test_the_new_tasks_must_fit_what_the_running_ones_left(self):
        self.step()
        self.finish_task(0)
        self.available = (4 << 20) + 700 * 1024       # 700 MiB over the floor: one 448 MiB task fits, two do not.
        self.step()
        self.assertEqual(len(self.tasks_running()), 1)
        self.available = 20 << 20
        self.step()
        self.assertEqual(len(self.tasks_running()), 3)        # The rest fill the free slots once the room is there.

    def test_the_reservation_is_the_declared_peaks_of_the_units_in_flight(self):
        self.step()
        self.assertEqual(x86_book.reservations("x86-munin"), 448)
        self.finish_task(0)
        self.step()
        self.assertEqual(x86_book.reservations("x86-munin"), 448 * 3)       # The long task and two short ones.
        self.finish_task(2)
        self.step()
        self.assertEqual(x86_book.reservations("x86-munin"), 448 * 2)       # The last task took the short one's place.
        for unit in self.sim.running():
            self.sim.finish(unit)
        self.step()
        self.assertEqual(x86_book.reservations("x86-munin"), 0)

    def test_a_booking_made_after_the_launch_sees_the_reservation(self):
        self.step()
        self.finish_task(0)
        self.step()
        x86.atomic(x86.base() / "snapshots" / "x86-munin.json", json.dumps(dict(self.row(), now=time.time())))
        with self.assertRaises(ValueError):
            x86_book.book("x86-munin", 16384 - 448 * 3 + 1, 600, "an-agent")
        x86_book.book("x86-munin", 16384 - 448 * 3, 600, "an-agent")

    def test_a_running_task_holds_its_slot_label(self):
        self.step()
        route = self.route()
        self.assertNotIn("x86-munin.0", route.ready())
        self.assertIn("x86-munin.1", route.ready())


class Drain(Lane):
    def test_a_stopped_request_drains_what_runs_and_credits_what_finishes(self):
        key = spool.enqueue("policy", workload=NAME)["id"]
        with patch.object(x86_lane, "LaneRoute", side_effect=lambda name, spec, request, **kw: self.route(folder=request)):
            spool.consume("policy", {}, None, None)
            self.folder = spool.get(key)["id"] + "-1"
            self.finish_task(0)
            self.now[0] += 100
            spool.consume("policy", {}, None, None)
            self.assertEqual(len(self.sim.running()), 2)
            (spool.path(key) / "stop").write_text("until-removed")
            self.now[0] += 100
            spool.consume("policy", {}, None, None)
            self.assertEqual(spool.get(key)["status"], "running")      # Draining: not ended yet.
            self.assertEqual(len(self.sim.started), 3)                  # And nothing new started.
            self.finish_task(2)
            self.now[0] += 100
            spool.consume("policy", {}, None, None)
            self.assertEqual(spool.get(key)["status"], "running")      # The long task still runs.
            self.finish_task(1)
            self.now[0] += 100
            spool.consume("policy", {}, None, None)
        item = spool.get(key)
        self.assertEqual((item["status"], item["failure"]), (spool.INTERRUPTED, "operator stop"))
        self.assertEqual(len(self.accepted()), 3)              # Every task that finished was credited.
        self.assertEqual(self.sim.stopped, [])                 # Nothing was killed.
        self.assertEqual(x86_lane.inflight(), {})

    def test_drain_starts_nothing(self):
        self.step()
        self.finish_task(0)
        self.step()
        started = len(self.sim.started)
        self.finish_task(2)
        self.assertEqual(x86_lane.drain(self.folder, NAME, route=self.route()), 1)
        self.assertEqual(len(self.sim.started), started)
        self.assertEqual(len(self.accepted()), 2)

    def test_the_restart_limit_hands_over_at_once(self):
        key = spool.enqueue("policy", workload=NAME)["id"]
        with patch.object(x86_lane, "LaneRoute", side_effect=lambda name, spec, request, **kw: self.route(folder=request)):
            spool.consume("policy", {}, None, None)
            item = spool.get(key)
            (self.root / "jobs" / (key + "-1")).rename(self.root / "jobs" / (key + "-3"))
            self.folder = key + "-3"
            item["attempts"] = 3
            spool.save(item)
            self.now[0] += 100
            spool.consume("policy", {}, None, None)
        old = spool.get(key)
        self.assertEqual((old["status"], old["failure"]), (spool.INTERRUPTED, "controller restart limit"))
        self.assertTrue(old["requeued_to"])
        self.assertEqual(len(x86_lane.inflight()), 1)              # The smoke unit is still out.

    def test_a_changed_build_is_interrupted_and_requeued_at_once_with_the_unit_still_out(self):
        key = spool.enqueue("policy", workload=NAME)["id"]
        with patch.object(x86_lane, "LaneRoute", side_effect=lambda name, spec, request, **kw: self.route(folder=request)):
            spool.consume("policy", {}, None, None)
            self.folder = spool.get(key)["id"] + "-1"
            item = spool.get(key)
            item["build"] = "something else"
            spool.save(item)
            self.now[0] += 100
            spool.consume("policy", {}, None, None)
            old = spool.get(key)
            self.assertEqual((old["status"], old["failure"]), (spool.INTERRUPTED, "reviewed build changed"))
            self.assertEqual(spool.get(old["requeued_to"])["requeued_from"], key)
            self.assertEqual(self.sim.stopped, [])
            self.finish_task(0)
            self.now[0] += 100
            spool.consume("policy", {}, None, None)
        self.assertEqual(len(self.accepted()), 1)                   # Landed and judged in the old folder.

    def test_a_spec_that_cannot_be_read_abandons_the_units(self):
        self.step()
        unit = self.sim.running()[0]
        with patch.object(job, "approved", side_effect=job.RegistryError("gone")), \
                patch.object(x86_hosts, "records", return_value=[dict(name="x86-munin")]), \
                patch.object(x86, "remote", self.sim):
            self.assertEqual(x86_lane.drain(self.folder, NAME), 0)
        self.assertEqual(self.sim.stopped, [unit])
        self.assertEqual(x86_lane.inflight(), {})
        batch = next(p.parent for p in self.batches())
        self.assertEqual(json.loads((batch / "checked").read_bytes())["lost"], ["x86-munin.0"])

    def test_a_request_that_ends_on_an_error_leaves_its_units_for_the_next_step(self):
        self.step()
        unit = self.sim.running()[0]
        item = dict(id="req", runner="general", lane=spool.X86, attempts=1, workload=NAME)
        with patch.object(job, "release", return_value=0), patch.object(x86, "remote", self.sim), \
                patch.object(spool, "save"), patch.object(spool.stow, "stow", return_value=0):
            spool.release_general(item)
        self.assertEqual(self.sim.stopped, [])            # Nothing is abandoned on an error.
        self.assertIn(unit, x86_lane.inflight())

    def test_a_paused_soaks_units_are_collected_by_the_next_request(self):
        self.step()
        self.finish_task(0)
        self.step()
        self.assertEqual(len(self.sim.running()), 2)
        unit = next(u for u in self.sim.running() if self.sim.task_of(u) == self.ids[2])
        self.sim.finish(unit)
        self.now[0] += 100
        with patch.object(x86_lane, "LaneRoute", side_effect=lambda name, spec, request, **kw: self.route(folder=request)):
            x86_lane.others("some-other-request")       # What a step of another request does first.
        self.assertEqual(len(self.accepted()), 2)
        self.assertNotIn(unit, x86_lane.inflight())


class Restart(Lane):
    cap = 4

    def test_a_restarted_controller_picks_its_units_up(self):
        self.step()
        self.finish_task(0)
        self.step()
        self.finish_task(2)
        x86_lane.MEMO.clear()           # A new process: no memory of any poll.
        self.step()
        self.assertEqual(len(self.accepted()), 2)
        self.assertEqual(len(x86_lane.inflight()), len(self.sim.running()))

    def test_a_slot_with_no_note_and_no_receipt_is_lost_without_an_attempt(self):
        self.step()
        batch = next(p.parent for p in self.batches())
        (batch / "x86-munin.0.detached").unlink()
        for path in x86_lane.inflight_dir().glob("*.json"):
            path.unlink()
        self.sim.units.clear()
        self.step()
        checked = json.loads((batch / "checked").read_bytes())
        self.assertEqual((checked["lost"], checked["failed"], checked["verified"]), (["x86-munin.0"], {}, []))
        self.assertEqual(len(self.batches()), 2)        # The smoke task goes out again on a slot it did not use.

    def test_a_finished_receipt_is_judged_after_a_crash_between_the_fetch_and_the_verdict(self):
        self.step()
        unit = self.sim.running()[0]
        batch = next(p.parent for p in self.batches())
        self.sim.finish(unit)
        # The crash: the receipt reached the folder and the ledger was cleared, no verdict was written.
        good = self.sim.units[unit]["out"]
        (batch / "x86-munin.0.zip").write_bytes(good)
        x86_lane.forget(unit)
        self.step()
        self.assertEqual(len(self.accepted()), 1)

    def test_a_crash_after_the_verdict_leaves_no_entry_behind(self):
        self.step()
        unit = self.sim.running()[0]
        batch = next(p.parent for p in self.batches())
        self.sim.finish(unit)
        (batch / "x86-munin.0.zip").write_bytes(self.sim.units[unit]["out"])
        x86_lane.finish(job.POOL / "jobs" / self.folder, batch, job.approved(NAME)[0], job.bundle_path(NAME, job.approved(NAME)[0]),
                        "x86-munin.0", json.loads((batch / "plan").read_bytes())["assignments"]["x86-munin.0"],
                        "receipt", False)
        self.assertIn(unit, x86_lane.inflight())        # forget() had not run.
        self.step()
        self.assertNotIn(unit, x86_lane.inflight())

    def test_the_ledger_entry_outlives_a_crash_before_the_verdict(self):
        self.step()
        unit = self.sim.running()[0]
        self.sim.finish(unit)
        self.now[0] += 100
        with patch.object(x86_lane, "finish", side_effect=RuntimeError("crash")):
            self.step()                                  # Deferred, not raised.
        self.assertIn(unit, x86_lane.inflight())        # Still counted: the verdict was never kept.

    def test_a_lost_slot_costs_no_attempt_and_a_refusal_is_counted(self):
        self.step()
        batch = next(p.parent for p in self.batches())
        (batch / "x86-munin.0.detached").unlink()
        for path in x86_lane.inflight_dir().glob("*.json"):
            path.unlink()
        self.sim.units.clear()
        self.step()
        attempts, previous, used, refusals, timed_out, running, verified = x86_lane.ledger(
            [p.parent for p in self.batches()][:1])
        self.assertEqual((sum(attempts.values()), dict(previous), sum(refusals.values())), (0, {}, 0))
        self.assertEqual(used, {"x86-munin.0"})

    def test_a_refusal_is_counted_and_costs_no_attempt(self):
        self.sim.start_reply = (x86.REFUSED, b"")
        self.step()
        attempts, previous, used, refusals, *_ = x86_lane.ledger([p.parent for p in self.batches()])
        self.assertEqual(refusals[self.ids[0]], 1)
        self.assertEqual(sum(attempts.values()), 0)
        self.assertTrue(previous[self.ids[0]])          # Not offered the same slot again.

    def test_a_running_unit_keeps_its_slot_out_of_the_tasks_choices(self):
        self.step()
        attempts, previous, used, refusals, timed_out, running, verified = x86_lane.ledger(
            [p.parent for p in self.batches()])
        self.assertEqual((running, dict(previous)), ({self.ids[0]: "x86-munin.0"}, {self.ids[0]: {"x86-munin.0"}}))

    def test_a_blocking_wave_of_the_old_controller_is_adopted_and_its_receipt_credited(self):
        self.step()
        unit = self.sim.running()[0]
        batch = next(p.parent for p in self.batches())
        note = json.loads((batch / "x86-munin.0.detached").read_bytes())
        x86_lane.forget(unit)                  # The old controller kept no ledger.
        self.assertEqual(x86_lane.inflight(), {})
        self.assertEqual(note["unit"], unit)
        self.assertFalse(x86_lane.vouched("x86-munin", self.row()))     # Until it is adopted the unit is foreign.
        self.step(advance=0)
        self.assertEqual(x86_lane.running_hosts(), {"x86-munin": [unit]})
        self.assertTrue(x86_lane.vouched("x86-munin", self.row()))
        self.sim.finish(unit)
        self.step()
        self.assertEqual(len(self.accepted()), 1)

    def test_a_note_for_a_host_that_is_gone_is_lost_not_adopted_forever(self):
        self.step()
        unit = self.sim.running()[0]
        batch = next(p.parent for p in self.batches())
        note = json.loads((batch / "x86-munin.0.detached").read_bytes())
        x86_lane.forget(unit)
        (batch / "x86-munin.0.detached").write_text(json.dumps(dict(note, host="x86-vanished")))
        self.step()
        self.assertEqual(x86_lane.inflight(), {})
        self.assertTrue((batch / "checked").exists())

    def test_a_unit_that_never_started_is_lost_after_the_gone_wait(self):
        self.step()
        unit = self.sim.running()[0]
        self.sim.units.pop(unit)                # The crash came after the record and before the launch.
        self.step(advance=60)
        self.assertEqual(len(x86_lane.inflight()), 1)
        self.step(advance=x86.GONE_SECONDS + 1)
        self.assertNotIn(unit, x86_lane.inflight())     # Given up on; the smoke task goes out again as a new attempt.
        self.assertEqual(len(self.sim.running()), 1)


class Apply(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        p = patch.object(x86_hosts, "POOL", Path(area.name))
        p.start()
        self.addCleanup(p.stop)
        # The controller's own spool too: unadopted() globs its .detached notes, and a live controller's
        # running wave must never leak into a test (it held munin here on Saga).
        q = patch.object(job, "POOL", Path(area.name))
        q.start()
        self.addCleanup(q.stop)
        self.members = {n: ("ready", dict(name=n), dict(python="3.12"), {}) for n in ("x86-munin", "x86-gangleri")}
        self.seen = []

    def entry(self, host, unit="u1"):
        x86.atomic(x86_lane.inflight_dir() / (unit + ".json"), json.dumps(dict(
            unit=unit, host=host, worker=host + ".0", folder="f", request="r", peak=1, disk=1, started=1.0)))

    def apply(self, **kw):
        def fake(run=None):
            members = x86.state()
            self.seen.append({n: s for n, (s, *_) in members.items()})
            return dict(configured=sum(s in ("pending", "ready") for s, *_ in members.values()), failed=0)
        with patch.object(x86, "state", lambda now=None: dict(self.members)), patch.object(x86, "apply", fake):
            return x86_lane.apply(**kw)

    def test_an_idle_host_is_applied_while_the_other_one_runs(self):
        self.entry("x86-gangleri")
        result = self.apply()
        self.assertEqual(self.seen, [{"x86-munin": "ready", "x86-gangleri": "held"}])
        self.assertEqual(result, dict(configured=1, failed=0, busy={"x86-gangleri": 1}))

    def test_with_nothing_running_every_host_is_applied(self):
        result = self.apply()
        self.assertEqual((result["configured"], "busy" in result), (2, False))

    def test_the_state_is_restored_afterwards(self):
        real = x86.state
        with patch.object(x86, "apply", lambda run=None: dict(configured=0, failed=0)):
            x86_lane.apply()
        self.assertIs(x86.state, real)
        with patch.object(x86, "apply", side_effect=RuntimeError("x")):
            with self.assertRaises(RuntimeError):
                x86_lane.apply()
        self.assertIs(x86.state, real)

    def test_the_lock_is_waited_for_not_given_up_on(self):
        calls = []

        def fake(run=None):
            calls.append(1)
            if len(calls) < 3:
                raise BlockingIOError
            return dict(configured=0, failed=0)
        slept = []
        with patch.object(x86, "apply", fake), patch.object(x86, "state", lambda now=None: {}):
            result = x86_lane.apply(wait=300, sleep=slept.append, clock=iter([0, 1, 2, 3]).__next__)
        self.assertEqual((len(calls), slept, result), (3, [5, 5], dict(configured=0, failed=0)))

    def test_it_gives_up_after_the_wait(self):
        def fake(run=None):
            raise BlockingIOError
        times = iter([0, 100, 400])
        with patch.object(x86, "apply", fake), patch.object(x86, "state", lambda now=None: {}):
            with self.assertRaises(BlockingIOError):
                x86_lane.apply(wait=300, sleep=lambda s: None, clock=lambda: next(times))

    def test_a_host_the_ledger_names_is_skipped_even_when_it_is_pending(self):
        self.members["x86-gangleri"] = ("pending", dict(name="x86-gangleri"), dict(python="3.12"), {})
        self.entry("x86-gangleri")
        self.apply()
        self.assertEqual(self.seen[0]["x86-gangleri"], "held")

    def test_an_unavailable_host_keeps_its_own_state(self):
        self.members["x86-gangleri"] = ("missing", None, {}, {})
        self.entry("x86-gangleri")
        self.apply()
        self.assertEqual(self.seen[0]["x86-gangleri"], "missing")


class Loopback(Lane):
    def test_a_loopback_task_is_refused_on_a_host_without_the_capability(self):
        self.step()
        route = self.route()
        rec = dict(x86_hosts.records()[0], mem_budget_mib=24576, max_tasks=2)
        route.hosts["x86-munin"] = (rec, {})
        folder = self.root / "jobs" / "scratch"
        folder.mkdir()
        row = dict(limits=dict(peak_ram_mib=448, scratch_mib=64, timeout_seconds=200, output_mib=1), network="loopback")
        self.assertEqual(route.start(folder, "x86-munin.1", row), "refused")
        self.assertEqual(len(self.sim.started), 1)             # Only the smoke task went out.

    def test_the_audit_drops_a_stale_loopback_helper_and_keeps_a_working_one(self):
        self.step()
        member = {"x86-munin": ("ready", dict(x86_hosts.records()[0], loopback={"x": 1}), self.row(), {})}
        for ready, kept in ((False, False), (True, True)):
            route = self.route()
            with patch.object(x86, "state", return_value=member), patch.object(x86, "loopback_ready", return_value=ready):
                _, admitted = route.audit(["x86-munin.1"], {"x86-munin.1": self.ids[2]})
            route.close()
            self.assertEqual(admitted, {"x86-munin.1"})
            self.assertEqual("loopback" in route.hosts["x86-munin"][0], kept)

    def test_plain_routing_still_refuses_a_loopback_task_a_host_cannot_take(self):
        self.step()
        self.finish_task(0)
        route = self.route()
        route.networks[self.ids[2]] = "loopback"
        route.ready()
        self.assertFalse(route.admit("x86-munin.1", self.ids[2], {}))
        self.assertTrue(route.admit("x86-munin.1", self.ids[3], {}))


class Progress(Lane):
    def test_a_failed_attempt_is_retried_on_another_slot_and_three_stop_the_request(self):
        self.step()
        unit = self.sim.running()[0]
        self.sim.finish(unit, out=b"not a receipt")
        self.step()
        self.assertEqual(self.tasks_running(), [self.ids[0]])       # The smoke task again, on the other slot.
        unit = self.sim.running()[0]
        self.sim.finish(unit, out=b"not a receipt")
        self.step()
        self.assertEqual(self.tasks_running(), [])                    # No slot left that has not tried it.

    def test_a_task_that_timed_out_over_an_hour_is_not_run_again(self):
        self.step()
        self.finish_task(0)
        self.step()
        unit = next(u for u in self.sim.running() if self.sim.task_of(u) == self.ids[1])
        row = self.sim.units[unit]["row"]
        self.sim.finish(unit, out=receipt(row, failure="ValueError", reason="Timeout", samples=[]))
        self.step()
        self.step()
        self.assertEqual(self.sim.tasks.count(self.ids[1]), 1)

    def test_a_unit_timing_out_over_an_hour_is_set_aside_in_the_ledger(self):
        self.step()
        self.finish_task(0)
        self.step()
        unit = next(u for u in self.sim.running() if self.sim.task_of(u) == self.ids[1])
        row = self.sim.units[unit]["row"]
        self.sim.finish(unit, out=receipt(row, failure="TimedOut", reason="Timeout", samples=[]))
        self.step()
        ledger = x86_lane.ledger([p.parent for p in self.batches()])
        self.assertEqual(ledger[4], {self.ids[1]})
        self.assertEqual(self.sim.tasks.count(self.ids[1]), 1)

    def test_a_refusal_to_reserve_storage_at_launch_holds_the_launch_only(self):
        self.step()
        self.finish_task(0)
        with patch.object(job, "reserved", side_effect=ValueError("Controller storage low")):
            with self.assertRaises(ValueError):
                self.step()                  # Nothing runs: the request fails, as before.
        self.assertEqual(self.sim.running(), [])
        self.assertEqual(self.sim.started, self.sim.started[:1])

    def test_a_refusal_to_reserve_storage_at_launch_leaves_the_running_units_alone(self):
        self.step()
        self.finish_task(0)
        self.step()
        self.finish_task(2)
        started = len(self.sim.started)
        with patch.object(job, "reserved", side_effect=ValueError("Controller storage low")):
            self.assertIsNone(self.step())
        self.assertEqual((len(self.sim.started), self.tasks_running()), (started, [self.ids[1]]))
        self.assertEqual(len(self.batches()), 2)         # No empty batch was left behind.

    def test_the_request_does_not_complete_while_a_unit_still_runs(self):
        self.step()
        self.finish_task(0)
        self.step()
        self.finish_task(2)
        self.step()
        self.finish_task(3)
        self.step()
        unit = self.sim.running()[0]
        row = self.sim.units[unit]["row"]
        (self.root / "jobs" / self.folder / "accepted" / (row["key"] + ".zip")).write_bytes(receipt(row))
        self.assertIsNone(self.step())                   # Every task is accepted, but its unit has not been collected.
        self.assertFalse((self.root / "jobs" / self.folder / "summary").exists())

    def test_a_unit_that_outlives_its_limits_is_stopped_and_lost(self):
        self.step()
        unit = self.sim.running()[0]
        seconds = job.task_limits(self.spec, self.spec["tasks"][0])["timeout_seconds"]
        late = time.time() - (seconds + x86.runtime_margin(seconds) + x86.DETACH_GRACE + 60)
        for path in (x86_lane.inflight_dir() / (unit + ".json"),
                     next(self.batches()[0].parent.glob("*.detached"))):
            data = json.loads(path.read_bytes())
            path.write_text(json.dumps(dict(data, started=late)))
        self.step()
        self.assertIn(unit, self.sim.stopped)
        self.assertNotIn(unit, x86_lane.inflight())

    def test_storage_low_holds_new_tasks_without_failing_the_running_ones(self):
        self.step()
        self.finish_task(0)
        with patch.object(job, "reserve_ok", side_effect=ValueError("Controller storage low")):
            with self.assertRaises(ValueError):          # Nothing runs and nothing can start: the request fails.
                self.step()
        self.assertEqual(self.tasks_running(), [])

    def test_storage_low_keeps_the_running_units_and_starts_none(self):
        self.step()
        self.finish_task(0)
        self.step()
        self.finish_task(2)
        started = len(self.sim.started)
        with patch.object(job, "reserve_ok", side_effect=ValueError("Controller storage low")):
            self.assertIsNone(self.step())
        self.assertEqual(len(self.sim.started), started)
        self.assertEqual(self.tasks_running(), [self.ids[1]])

    def test_the_launch_budget_counts_the_receipts_still_to_come(self):
        self.step()
        self.finish_task(0)
        seen = []
        real = job.reserved

        def spying(root, nbytes):
            seen.append(nbytes)
            return real(root, nbytes)
        with patch.object(job, "reserved", spying):
            self.step()
        self.assertEqual(seen, [2 * (1 + 1) * job.MIB])         # The new smoke task's receipt and nothing before.


class Guard(Lane):
    """An unexpected error in a step is logged and deferred: the units and the ledger stay."""

    def unit(self):
        return self.sim.running()[0]

    def test_an_error_while_settling_keeps_the_unit_and_it_completes_next_step(self):
        self.step()
        unit = self.unit()
        self.sim.finish(unit)
        real = REAL.settle
        with patch.object(REAL, "settle", side_effect=OSError("disk")):
            self.step()
        self.assertIn(unit, x86_lane.inflight())
        self.assertEqual(self.accepted(), [])
        self.step()
        self.assertEqual(len(self.accepted()), 1)
        self.assertNotIn(unit, x86_lane.inflight())
        self.assertEqual(x86_lane.FAILS, {})

    def test_an_error_in_a_poll_keeps_the_unit(self):
        self.step()
        unit = self.unit()
        with patch.object(REAL, "poll", side_effect=AttributeError("bug")):
            self.step()
        self.assertEqual((self.sim.stopped, list(x86_lane.inflight())), ([], [unit]))
        self.finish_task(0)
        self.step()
        self.assertEqual(len(self.accepted()), 1)

    def test_a_receipt_that_does_not_arrive_whole_is_fetched_again(self):
        self.step()
        unit = self.unit()
        self.sim.finish(unit)
        with patch.object(REAL, "poll", side_effect=OSError("Could not fetch a detached receipt whole")):
            self.step()
        self.assertEqual(self.sim.stopped, [])
        self.step()
        self.assertEqual(len(self.accepted()), 1)

    def test_a_unit_that_keeps_failing_is_lost_without_an_attempt_and_the_request_goes_on(self):
        self.step()
        unit = self.unit()
        with patch.object(REAL, "poll", side_effect=AttributeError("bug")):
            for _ in range(x86_lane.RETRY_LIMIT - 1):
                self.step()
                self.assertIn(unit, x86_lane.inflight())
            self.step()
        self.assertNotIn(unit, x86_lane.inflight())
        self.assertIn(unit, self.sim.stopped)
        batch = next(p.parent for p in self.batches())
        self.assertEqual(json.loads((batch / "checked").read_bytes())["lost"], ["x86-munin.0"])
        self.assertEqual(x86_lane.FAILS, {})
        attempts = x86_lane.ledger([p.parent for p in self.batches()])[0]
        self.assertEqual(sum(attempts.values()), 0)
        self.step()                                         # The smoke task goes out again.
        self.assertEqual(len(self.sim.running()), 1)

    def test_a_good_step_resets_the_count(self):
        self.step()
        with patch.object(REAL, "poll", side_effect=AttributeError("bug")):
            for _ in range(x86_lane.RETRY_LIMIT - 1):
                self.step()
        self.step()
        self.assertEqual(x86_lane.FAILS, {})
        with patch.object(REAL, "poll", side_effect=AttributeError("bug")):
            for _ in range(x86_lane.RETRY_LIMIT - 1):
                self.step()
        self.assertEqual(len(x86_lane.inflight()), 1)

    def test_an_error_in_a_whole_batch_folder_defers_then_gives_it_up(self):
        self.step()
        unit = self.unit()
        with patch.object(x86_lane, "classify", side_effect=RuntimeError("bug")):
            for _ in range(x86_lane.RETRY_LIMIT - 1):
                self.step()
            self.assertIn(unit, x86_lane.inflight())
            self.assertEqual(self.sim.stopped, [])
            self.step()
        self.assertNotIn(unit, x86_lane.inflight())
        self.assertIn(unit, self.sim.stopped)
        batch = next(p.parent for p in self.batches()[:1])
        self.assertEqual(json.loads((batch / "checked").read_bytes())["lost"], ["x86-munin.0"])

    def test_a_good_step_resets_the_folders_count_too(self):
        self.step()
        unit = self.unit()
        with patch.object(x86_lane, "classify", side_effect=RuntimeError("bug")):
            for _ in range(x86_lane.RETRY_LIMIT - 1):
                self.step()
        self.step()
        with patch.object(x86_lane, "classify", side_effect=RuntimeError("bug")):
            for _ in range(x86_lane.RETRY_LIMIT - 1):
                self.step()
        self.assertIn(unit, x86_lane.inflight())

    def test_a_launch_error_with_units_out_defers_and_without_any_raises(self):
        with patch.object(REAL, "audit", side_effect=RuntimeError("bug")):
            with self.assertRaises(RuntimeError):
                self.step()
        self.step()
        self.finish_task(0)
        self.step()
        self.assertEqual(len(self.sim.running()), 2)
        self.finish_task(2)
        with patch.object(REAL, "audit", side_effect=RuntimeError("bug")):
            self.assertIsNone(self.step())                 # The long unit still runs: deferred.
        self.assertEqual(self.tasks_running(), [self.ids[1]])
        self.assertEqual(len(self.accepted()), 2)

    def test_the_known_stops_still_raise_with_units_out(self):
        self.step()
        self.finish_task(0)
        self.step()
        with patch.object(job, "reserve_ok", side_effect=ValueError("Controller storage low")):
            self.assertIsNone(self.step())


class Evidence(Lane):
    cap = 6         # A task's three attempts need three slot names that no running unit holds.

    def test_a_task_whose_slot_names_are_all_held_or_used_waits_for_one(self):
        self.cap = 4
        x86_hosts.update("x86-munin", mem_budget=24576, max_tasks=4)
        self.step()
        self.finish_task(0)
        self.step()
        for _ in range(2):
            unit = next(u for u in self.sim.running() if self.sim.task_of(u) == self.ids[2])
            self.sim.finish(unit, out=b"not a receipt")
            self.step()
        self.assertNotIn(self.ids[2], self.tasks_running())     # Two names burned, two held: it waits.
        self.finish_task(3)
        self.step()
        self.assertIn(self.ids[2], self.tasks_running())        # The freed name takes its third attempt.

    def test_a_task_with_repeated_bad_evidence_is_closed_failed_and_the_rest_runs_to_the_end(self):
        # 2026-12-22: before, the third bad receipt of one task ended the request InvalidEvidence once its units
        # had ended. Now that task is closed failed and the request completes with it listed.
        self.step()
        self.finish_task(0)
        self.step()                                       # The long task and both short ones.
        for _ in range(3):
            unit = next(u for u in self.sim.running() if self.sim.task_of(u) == self.ids[2])
            self.sim.finish(unit, out=b"not a receipt")
            self.assertIsNone(self.step())
        self.assertIn(self.ids[1], self.tasks_running())
        self.assertEqual(self.sim.stopped, [])
        started = len(self.sim.started)
        self.step()
        self.assertNotIn(self.ids[2], self.sim.tasks[started:])     # never planned again
        for unit in self.sim.running():
            self.sim.finish(unit)
        summary = None
        for _ in range(4):
            summary = self.step() or summary
            for unit in self.sim.running():
                self.sim.finish(unit)
        self.assertEqual(list(summary["failed_tasks"]), [self.ids[2]])
        self.assertEqual(summary["accepted"], 3)
        job.validate(summary, NAME)


class LaunchBudget(Lane):
    def test_the_launch_budget_adds_the_receipts_of_the_units_still_out(self):
        self.step()
        self.finish_task(0)
        seen = []
        real = job.reserved

        def spying(root, nbytes):
            seen.append(nbytes)
            return real(root, nbytes)
        with patch.object(job, "reserved", spying):
            self.step()                         # Starts the long task and a short one.
            self.finish_task(2)
            self.step()                         # Starts the last one, beside the long task.
        self.assertEqual(seen, [2 * 2 * job.MIB, 2 * 2 * job.MIB])


class Handover(Lane):
    """A pin change with 5 to 10 hour units out: the lane goes on with the successor at once."""
    cap = 2

    def consume(self, times=1):
        with patch.object(x86_lane, "LaneRoute", side_effect=lambda name, spec, request, **kw: self.route(folder=request)):
            for _ in range(times):
                self.now[0] += 100
                spool.consume("policy", {}, None, None)

    def change_pin(self, key, tag="other"):
        item = spool.get(key)
        item["build"] = tag
        spool.save(item)

    def start_chain(self):
        """Old request with the long task and one short one out, then the build changes."""
        self.key = spool.enqueue("policy", workload=NAME)["id"]
        self.consume()                                    # The smoke task goes out.
        self.folder = self.key + "-1"
        self.finish_task(0)
        self.consume()                                    # Judged; the long task and a short one go out.
        self.assertEqual(sorted(self.tasks_running()), sorted([self.ids[1], self.ids[2]]))
        self.finish_task(2)
        self.change_pin(self.key)
        self.consume()                                    # Hand-over: the old request is interrupted, requeued.
        self.new = spool.get(self.key)["requeued_to"]
        self.consume()                                    # The successor starts and takes the free slot.
        self.old_folder = self.key + "-1"
        self.folder = self.new + "-1"

    def started_tasks(self):
        return list(self.sim.tasks)

    def test_the_successor_fills_the_free_slots_while_the_long_unit_runs(self):
        self.start_chain()
        self.assertEqual(spool.get(self.key)["status"], spool.INTERRUPTED)
        self.assertEqual(spool.get(self.new)["status"], "running")
        self.assertIn(self.ids[1], self.tasks_running())            # The long unit was not touched.
        self.assertEqual(self.sim.stopped, [])
        self.assertGreater(len(self.tasks_running()), 1)            # A slot was used by the successor.

    def test_the_task_in_flight_for_the_predecessor_is_not_started_again(self):
        self.start_chain()
        self.consume(6)
        self.assertEqual(self.started_tasks().count(self.ids[1]), 1)

    def test_the_receipt_is_credited_to_the_successor_once(self):
        self.start_chain()
        self.consume(3)
        self.finish_task(1)
        self.consume(3)
        key = job.key(self.ids[1])
        self.assertIn(key, self.accepted())
        carried = json.loads((self.root / "jobs" / self.folder / "carried").read_bytes())
        self.assertEqual(carried["tasks"][key], self.key)
        self.assertEqual(list(carried["tasks"]).count(key), 1)
        self.assertEqual(self.started_tasks().count(self.ids[1]), 1)
        self.assertEqual(os.stat(self.root / "jobs" / self.folder / "accepted" / (key + ".zip")).st_ino,
                         os.stat(self.root / "jobs" / self.old_folder / "accepted" / (key + ".zip")).st_ino)

    def test_the_successor_completes_only_after_the_long_unit_lands(self):
        self.start_chain()
        for _ in range(8):                                  # Everything else is done meanwhile.
            self.consume()
            for index in (0, 2, 3):
                try:
                    self.finish_task(index)
                except StopIteration:
                    pass
        self.consume(2)
        self.assertEqual(spool.get(self.new)["status"], "running")
        self.assertEqual(len(x86_lane.inflight()), 1)
        self.finish_task(1)
        self.consume(3)
        done = spool.get(self.new)
        self.assertEqual(done["status"], "completed")
        self.assertEqual(self.started_tasks().count(self.ids[1]), 1)
        self.assertEqual(x86_lane.inflight(), {})

    def test_the_old_request_is_stowed_again_when_its_last_unit_lands(self):
        self.start_chain()
        self.consume(2)
        self.finish_task(1)
        self.consume(2)
        self.assertTrue(spool.get(self.key).get("landed"), spool.get(self.key))
        stowed = json.loads((self.root / "jobs" / self.old_folder / "stowed").read_bytes())
        self.assertIn(job.key(self.ids[1]), stowed["tasks"])

    def blocking_wave(self):
        """What the old blocking controller leaves: notes in the batch folder, no ledger entry."""
        self.key = spool.enqueue("policy", workload=NAME)["id"]
        self.consume()
        self.folder = self.key + "-1"
        self.finish_task(0)
        self.consume()                                    # The long task and a short one are out (cap 2).
        self.units = {self.sim.task_of(u): u for u in self.sim.running()}
        self.assertEqual(len(self.units), 2)
        for path in x86_lane.inflight_dir().glob("*.json"):
            path.unlink()                                 # The old controller wrote no ledger.
        self.assertEqual(x86_lane.inflight(), {})
        self.old_folder = self.folder
        self.change_pin(self.key)
        self.consume()                                    # First pass on the new code: handed over.
        self.new = spool.get(self.key)["requeued_to"]

    def test_a_blocking_wave_handed_over_on_the_first_pass_is_adopted_and_credited_once(self):
        self.blocking_wave()
        self.assertEqual(spool.get(self.key)["status"], spool.INTERRUPTED)
        before = len(self.sim.tasks)
        self.consume()                                    # The successor's first step adopts, then plans.
        self.folder = self.new + "-1"
        entries = x86_lane.inflight()
        self.assertEqual(set(entries), set(self.units.values()))
        self.assertEqual({e["request"] for e in entries.values()}, {self.old_folder})
        self.assertEqual({e["workload"] for e in entries.values()}, {NAME})
        self.consume(3)
        self.assertEqual(len(self.sim.tasks), before)     # Admission counts them: both slots are held.
        self.assertEqual(sorted(self.sim.tasks).count(self.ids[1]), 1)
        short = next(u for t, u in self.units.items() if t != self.ids[1])
        self.sim.finish(short)
        self.consume(2)
        self.assertEqual(self.sim.tasks.count(self.ids[1]), 1)
        old = self.root / "jobs" / self.old_folder / "accepted"
        self.assertEqual(len(list(old.glob("*.zip"))), 2)  # Judged and accepted in the old folder (and smoke).
        self.sim.finish(self.units[self.ids[1]])
        for _ in range(3):
            self.consume()
        key = job.key(self.ids[1])
        carried = json.loads((self.root / "jobs" / (self.new + "-1") / "carried").read_bytes())
        self.assertEqual(list(carried["tasks"]).count(key), 1)
        self.assertEqual(carried["tasks"][key], self.key)
        self.assertEqual(self.sim.stopped, [])

    def test_the_adopt_pass_leaves_settled_notes_and_other_ledgered_units_alone(self):
        self.blocking_wave()
        old = self.root / "jobs" / self.old_folder / "wave-0001"
        notes = sorted(old.glob("*.detached"))
        self.assertTrue(notes)
        (old / (notes[0].stem + ".result")).write_text("{}")
        x86_lane.adopt_all()
        self.assertEqual(len(x86_lane.inflight()), len(notes) - 1)
        (old / "checked").write_text("{}")
        for path in x86_lane.inflight_dir().glob("*.json"):
            path.unlink()
        x86_lane.adopt_all()
        self.assertEqual(x86_lane.inflight(), {})

    def test_a_note_with_an_unreadable_plan_is_deferred_not_fatal(self):
        self.blocking_wave()
        (self.root / "jobs" / self.old_folder / "wave-0001" / "plan").write_text("junk")
        x86_lane.adopt_all()
        self.assertEqual(x86_lane.inflight(), {})
        self.consume()                                    # The step still runs.

    def test_one_bad_note_does_not_keep_the_others_from_being_adopted(self):
        self.blocking_wave()
        plan = self.root / "jobs" / self.old_folder / "wave-0001" / "plan"
        data = json.loads(plan.read_bytes())
        broken = sorted(data["assignments"])[0]
        del data["assignments"][broken]
        plan.write_text(json.dumps(data))
        x86_lane.adopt_all()
        self.assertEqual(len(x86_lane.inflight()), 1)

    def test_a_failure_reading_the_spool_never_stops_a_step(self):
        self.blocking_wave()
        with patch.object(x86_lane, "unsettled", side_effect=OSError("disk")):
            x86_lane.adopt_all()
        self.assertEqual(x86_lane.inflight(), {})

    def test_a_ledgered_unit_is_not_adopted_again(self):
        self.blocking_wave()
        x86_lane.adopt_all()
        unit = sorted(x86_lane.inflight())[0]
        path = x86_lane.inflight_dir() / (unit + ".json")
        entry = json.loads(path.read_bytes())
        path.write_text(json.dumps(dict(entry, peak=999)))
        x86_lane.adopt_all()
        self.assertEqual(x86_lane.inflight()[unit]["peak"], 999)

    def test_the_units_are_in_the_ledger_before_the_reservations_are_written(self):
        for call in ("step", "drain"):
            self.blocking_wave()
            seen = []
            route = self.route(folder=self.old_folder)
            real = route.sync_reservations
            route.sync_reservations = lambda: seen.append(len(x86_lane.inflight())) or real()
            if call == "drain":
                x86_lane.drain(self.old_folder, NAME, route=route)
            else:
                x86_lane.submit({}, None, self.old_folder, NAME, route=route)
            self.assertEqual(seen[0], 2, call)
            for path in x86_lane.inflight_dir().glob("*.json"):
                path.unlink()
            for path in (self.root / "jobs").glob("*"):
                shutil.rmtree(path)
            for item in spool.ids():
                shutil.rmtree(spool.path(item))
            self.sim.units.clear()
            self.sim.tasks.clear()

    def test_a_note_without_a_host_is_ignored_by_apply_and_adoption(self):
        self.blocking_wave()
        for path in (self.root / "jobs" / self.old_folder / "wave-0001").glob("*.detached"):
            path.write_text(json.dumps(dict(unit="u-" + path.stem)))
        self.assertEqual(list(x86_lane.glob_notes()), [])
        x86_lane.adopt_all()
        self.assertEqual(x86_lane.inflight(), {})

    def test_a_drain_adopts_first_too(self):
        self.blocking_wave()
        self.assertEqual(x86_lane.drain(self.old_folder, NAME, route=self.route(folder=self.old_folder)), 2)
        self.assertEqual(len(x86_lane.inflight()), 2)

    def land_in_the_old_folder_without_a_successor_step(self):
        """The blocking wave's units end and are accepted in the old folder while the successor, whose hosts
        are pending role, does not step."""
        self.blocking_wave()
        with patch.object(x86_lane, "adopt_all"):         # The successor's first step ran before adoption existed.
            self.consume()
        x86_lane.adopt_all()                              # Adopted since; the successor has not stepped.
        self.folder = self.new + "-1"
        for unit in self.units.values():
            self.sim.finish(unit)
        self.now[0] += 100
        x86_lane.drain(self.old_folder, NAME, route=self.route(folder=self.old_folder))
        self.old_accepted = {p.stem for p in (self.root / "jobs" / self.old_folder / "accepted").glob("*.zip")}
        self.assertTrue({job.key(self.ids[1]), job.key(self.ids[2])} <= self.old_accepted)
        self.assertEqual(x86_lane.inflight(), {})
        path = self.root / "jobs" / self.folder / "carried"
        self.assertFalse({job.key(self.ids[1]), job.key(self.ids[2])} & set(
            json.loads(path.read_bytes())["tasks"] if path.is_file() else {}))

    def carried(self):
        return json.loads((self.root / "jobs" / self.folder / "carried").read_bytes())

    def test_receipts_that_landed_before_the_successor_stepped_are_credited_and_not_rerun(self):
        self.land_in_the_old_folder_without_a_successor_step()
        before = list(self.sim.tasks)
        self.consume()
        carried = self.carried()
        for index in (1, 2):
            self.assertEqual(carried["tasks"][job.key(self.ids[index])], self.key)
            self.assertIn(job.key(self.ids[index]), self.accepted())
        for _ in range(3):
            self.consume()
        for index in (1, 2):
            self.assertEqual(self.sim.tasks.count(self.ids[index]), before.count(self.ids[index]))
        self.assertEqual(self.sim.tasks.count(self.ids[3]) <= 1, True)

    def test_a_receipt_is_credited_once_however_many_steps_follow(self):
        self.land_in_the_old_folder_without_a_successor_step()
        for _ in range(4):
            self.consume()
        carried = self.carried()
        self.assertEqual(sorted(carried["tasks"]), sorted(set(carried["tasks"])))
        key = job.key(self.ids[1])
        self.assertEqual(os.stat(self.root / "jobs" / self.folder / "accepted" / (key + ".zip")).st_nlink, 3)
        self.assertEqual(carried["sources"], [self.key])

    def test_an_earlier_source_of_a_carried_task_is_not_replaced(self):
        self.land_in_the_old_folder_without_a_successor_step()
        self.consume()
        path = self.root / "jobs" / self.folder / "carried"
        data = json.loads(path.read_bytes())
        data["tasks"][job.key(self.ids[1])] = "1797880000000000000-origin00000"
        path.write_text(json.dumps(data))
        self.consume(2)
        self.assertEqual(self.carried()["tasks"][job.key(self.ids[1])], "1797880000000000000-origin00000")

    def test_only_what_a_predecessor_accepted_is_carried_never_the_requests_own_work(self):
        self.land_in_the_old_folder_without_a_successor_step()
        for _ in range(6):
            self.consume()
            for unit in list(self.sim.running()):
                self.sim.finish(unit)
        self.assertTrue(set(self.carried()["tasks"]) <= {job.key(self.ids[1]), job.key(self.ids[2])})
        self.assertGreater(len(self.accepted()), 3)                 # It did run work of its own.

    def test_a_predecessor_without_a_worker_digest_is_never_credited(self):
        self.land_in_the_old_folder_without_a_successor_step()
        for folder in (self.old_folder, self.folder):
            context = self.root / "jobs" / folder / "context"
            data = json.loads(context.read_bytes())
            data.pop("worker", None)
            context.write_text(json.dumps(data))
        self.consume(2)
        path = self.root / "jobs" / self.folder / "carried"
        self.assertNotIn(job.key(self.ids[1]), json.loads(path.read_bytes())["tasks"] if path.is_file() else {})

    def test_an_unreadable_predecessor_context_never_stops_the_step(self):
        self.land_in_the_old_folder_without_a_successor_step()
        (self.root / "jobs" / self.old_folder / "context").write_text("junk")
        self.consume(2)
        path = self.root / "jobs" / self.folder / "carried"
        self.assertNotIn(job.key(self.ids[1]), json.loads(path.read_bytes())["tasks"] if path.is_file() else {})

    def test_the_old_smoke_receipt_is_not_credited_when_it_landed_unseen(self):
        self.land_in_the_old_folder_without_a_successor_step()
        self.assertIn(job.key(self.ids[0]), self.old_accepted)
        self.consume(3)
        self.assertNotIn(job.key(self.ids[0]), self.carried()["tasks"])
        self.assertEqual(self.sim.tasks.count(self.ids[0]), 2)       # The successor ran its own.

    def test_a_receipt_judged_under_another_worker_or_bundle_is_not_credited(self):
        self.land_in_the_old_folder_without_a_successor_step()
        for field in ("worker", "bundle", "manifest", "workload"):
            context = self.root / "jobs" / self.old_folder / "context"
            original = context.read_bytes()
            context.write_text(json.dumps(dict(json.loads(original), **{field: "x" * 8})))
            self.consume()
            path = self.root / "jobs" / self.folder / "carried"
            carried = json.loads(path.read_bytes())["tasks"] if path.is_file() else {}
            self.assertNotIn(job.key(self.ids[1]), carried, field)
            context.write_bytes(original)

    def test_the_smoke_task_runs_fresh_for_the_successor(self):
        self.key = spool.enqueue("policy", workload=NAME)["id"]
        self.consume()
        self.folder = self.key + "-1"
        self.change_pin(self.key)
        self.consume(2)
        self.assertEqual(self.started_tasks().count(self.ids[0]), 2)

    def put(self, request, worker, unit, task):
        """A ledger entry of `request` whose plan row is for `task`."""
        folder = self.root / "jobs" / request / "wave-0000"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "plan").write_text(json.dumps(dict(assignments={worker: dict(key=job.key(task))})))
        x86_lane.inflight_dir().mkdir(parents=True, exist_ok=True)
        (x86_lane.inflight_dir() / (unit + ".json")).write_text(json.dumps(dict(
            unit=unit, host="x86-munin", worker=worker, folder=str(folder), request=request, peak=1, disk=1,
            started=1.0)))

    def test_only_the_units_of_the_chain_are_held_for_the_successor(self):
        key = spool.enqueue("policy", workload=NAME)["id"]
        self.consume()
        self.folder = key + "-1"
        stranger = "1797880000000000001-aaaaaaaaaaaa-1"
        self.put(stranger, "x86-munin.1", "u-stranger", self.ids[2])
        self.put(key + "-0", "x86-munin.0", "u-earlier-attempt", self.ids[1])
        held = x86_lane.chain_units(self.root / "jobs" / (key + "-2"), self.spec)
        self.assertEqual(held, {job.key(self.ids[1]): key + "-0", job.key(self.ids[0]): key + "-1"})

    def test_the_units_of_another_manifest_are_stopped_not_credited(self):
        self.start_chain()
        context = self.root / "jobs" / self.old_folder / "context"
        context.write_text(json.dumps(dict(json.loads(context.read_bytes()), manifest="0" * 64)))
        with patch.object(x86, "remote", lambda rec, argv, **kw: self.sim(rec, argv, **kw)):
            self.consume(2)
        self.assertTrue(self.sim.stopped)                               # Drain stopped them: not judged.
        carried = json.loads((self.root / "jobs" / self.folder / "carried").read_bytes())
        self.assertNotIn(job.key(self.ids[1]), carried["tasks"])

    def test_the_old_smoke_receipt_is_never_credited_to_the_successor(self):
        self.key = spool.enqueue("policy", workload=NAME)["id"]
        self.consume()
        self.folder = self.key + "-1"
        self.change_pin(self.key)
        self.consume(2)
        old_smoke = next(u for u, e in x86_lane.inflight().items() if e["request"] == self.key + "-1")
        self.sim.finish(old_smoke)
        self.consume(3)
        path = self.root / "jobs" / self.folder / "carried"
        carried = json.loads(path.read_bytes())["tasks"] if path.is_file() else {}
        self.assertNotIn(job.key(self.ids[0]), carried)

    def test_an_operator_stop_still_drains_without_a_requeue(self):
        self.start_chain()
        (spool.path(self.new) / "stop").write_text("until-removed")
        self.consume(2)
        self.assertEqual(spool.get(self.new)["status"], "running")      # Draining its own unit.
        self.assertFalse(spool.get(self.new).get("requeued_to"))
        self.assertEqual(self.sim.stopped, [])

    def test_the_loop_guard_stops_a_chain_that_never_receives_anything(self):
        key = spool.enqueue("policy", workload=NAME)["id"]
        self.consume()
        chain = [key]
        for round_ in range(3):
            self.change_pin(chain[-1], "tag%d" % round_)
            self.consume()
            successor = spool.get(chain[-1]).get("requeued_to")
            if successor is None:
                break
            chain.append(successor)
        last = spool.get(chain[-1])
        self.assertIn("restart stops in a row", last.get("not_requeued", ""))
        self.assertEqual(len(chain), 3)


class Crash(BaseException):
    """A controller killed mid-step (SIGTERM at deploy, OOM, power)."""


def rewrap(old, new):
    """`new` in place of the simulator `old`. A batched session is answered through `new` too, one unit at a
    time, so a fault it injects into a poll or a fetch also reaches the sweep."""
    def entry(rec, argv, timeout=60, token=None, conf=None, detach=None):
        if token is None and len(argv) > 4 and argv[4] == x86_lane.SWEEP:
            return old.sweep(rec, argv, timeout, via=new)
        return new(rec, argv, timeout, token, conf, detach)
    entry.__dict__.update(units=old.units, running=old.running, stopped=old.stopped, log=old.log,
                          started=old.started, tasks=old.tasks, task_of=old.task_of, sweep=old.sweep)
    return entry


class Review(Lane):
    """The adversarial review's proofs of ce60758: each asserts the behaviour that was missing."""
    cap = 2

    def setUp(self):
        super().setUp()
        # Nothing here may reach a real host: abandon() goes through x86.remote, which is the simulator.
        patcher = patch.object(x86, "remote", lambda rec, argv, **kw: self.sim(rec, argv, **kw))
        patcher.start()
        self.addCleanup(patcher.stop)

    def to_two_running(self):
        self.step()
        self.finish_task(0)
        self.step()          # launches ids[1] (long) and ids[2]
        self.assertEqual(len(self.sim.running()), 2)

    def accepted_ids(self):
        keys = set(self.accepted())
        return [t for t in self.ids if job.key(t) in keys]

    def attempts(self, index):
        waves = sorted(q.parent for q in (self.root / "jobs" / self.folder).glob("wave-*/plan"))
        return x86_lane.ledger(waves)[0][self.ids[index]]

    def test_a_test_cannot_reach_a_real_host(self):
        with self.assertRaises(AssertionError):
            REAL_REMOTE(x86_hosts.records()[0], ["/usr/bin/true"])

    def test_F1_a_verifier_outage_defers_and_keeps_the_receipt_and_the_running_units(self):
        self.to_two_running()
        done = self.finish_task(2)
        long_unit = next(u for u in self.sim.running())
        with patch.object(job, "verify", side_effect=job.VerifierUnreachable("sandbox down")):
            for _ in range(x86_lane.RETRY_LIMIT + 2):       # An outage is never counted against the unit.
                self.step()
        self.assertNotIn(long_unit, self.sim.stopped)
        self.assertIn(done, self.sim.units, "the finished receipt was discarded host-side before it was kept")
        self.assertEqual(self.accepted_ids(), [self.ids[0]])
        self.step()
        self.assertIn(self.ids[2], self.accepted_ids())     # The verifier is back: the receipt on disk is judged.
        self.step()
        self.assertNotIn(done, self.sim.units)              # And only now is it removed from the host.

    def test_F1_an_error_that_ends_the_request_stops_nothing(self):
        self.to_two_running()
        item = dict(id="req", runner="general", lane=spool.X86, attempts=1, workload=NAME)
        with patch.object(job, "release", return_value=0), patch.object(spool, "save"), \
                patch.object(spool.stow, "stow", return_value=0):
            spool.release_general(item)
        self.assertEqual(self.sim.stopped, [])

    def test_F1_no_room_for_the_record_is_no_attempt_and_no_error(self):
        with patch.object(REAL, "note", side_effect=OSError(28, "No space left on device")):
            self.step()
        self.assertEqual(self.sim.started, [])
        self.assertEqual(self.attempts(0), 0)
        self.step()
        self.assertEqual(len(self.sim.running()), 1)            # The smoke task goes out again.

    def test_F2_a_crash_before_the_zip_is_written_loses_no_receipt(self):
        self.to_two_running()
        self.finish_task(2)
        with patch.object(REAL, "settle", side_effect=Crash):
            with self.assertRaises(Crash):
                self.step()
        x86_lane.MEMO.clear()
        for _ in range(4):
            self.step(advance=70)
        self.assertIn(self.ids[2], self.accepted_ids())

    def test_F2_the_host_keeps_the_receipt_until_the_verdict_is_kept(self):
        self.step()
        unit = self.sim.running()[0]
        self.sim.finish(unit)
        with patch.object(x86_lane, "finish", side_effect=RuntimeError("crash")):
            self.step()
        self.assertIn(unit, self.sim.units)                 # Not discarded.
        self.assertFalse([e for e in self.sim.log if e[0] == "discard"])
        self.step()
        self.assertEqual(len(self.accepted()), 1)
        self.assertNotIn(unit, self.sim.units)
        self.assertIn(("discard", unit), self.sim.log)

    def test_F2_a_zip_is_whole_or_absent(self):
        target = self.root / "x.zip"
        with patch.object(os, "replace", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                x86_general.write_whole(target, b"data")
        self.assertFalse(target.exists())
        x86_general.write_whole(target, b"data")
        self.assertEqual((target.read_bytes(), list(self.root.glob("x.zip.part"))), (b"data", []))

    def test_F2_a_receipt_on_disk_is_judged_before_the_ledger_is_asked(self):
        self.step()
        unit = self.sim.running()[0]
        batch = next(p.parent for p in self.batches())
        self.sim.finish(unit)
        (batch / "x86-munin.0.zip").write_bytes(self.sim.units[unit]["out"])
        self.assertIn(unit, x86_lane.inflight())             # The ledger still lists the unit as running.
        self.step()
        self.assertEqual(len(self.accepted()), 1)

    def test_F3_apply_does_not_pass_a_host_with_unadopted_running_units(self):
        self.step()
        unit = self.sim.running()[0]
        (x86_lane.inflight_dir() / (unit + ".json")).unlink()     # The blocking controller wrote no entry.
        self.assertIn(unit, self.row()["lane"]["units"])
        seen = {}

        def fake_apply(run=None):
            seen.update({n: s for n, (s, *_) in x86.state().items()})
            return dict(configured=1, failed=0)
        with patch.object(x86, "apply", fake_apply):
            result = x86_lane.apply(wait=0)
        self.assertEqual(seen["x86-munin"], "held")
        self.assertEqual(result["busy"], {"x86-munin": 1})

    def test_F3_the_probe_rows_units_alone_hold_the_host(self):
        self.step()
        unit = self.sim.running()[0]
        (x86_lane.inflight_dir() / (unit + ".json")).unlink()
        for note in self.root.glob("jobs/*/wave-*/*.detached"):
            note.unlink()
        member = {"x86-munin": ("ready", x86_hosts.records()[0], self.row(), {})}
        self.assertEqual(x86_lane.unadopted(member, {}), {"x86-munin": [unit]})
        self.assertEqual(x86_lane.unadopted(member, {"x86-munin": [unit]}), {"x86-munin": [unit]})
        member["x86-munin"] = ("ready", x86_hosts.records()[0], dict(self.row(), lane="junk"), {})
        self.assertEqual(x86_lane.unadopted(member, {}), {"x86-munin": ["unknown"]})   # Unreadable: held.

    def test_F3_an_unsettled_note_holds_the_host_even_before_any_probe_shows_it(self):
        self.step()
        unit = self.sim.running()[0]
        (x86_lane.inflight_dir() / (unit + ".json")).unlink()
        self.foreign = []
        self.sim.units[unit]["active"] = True
        row = self.row()
        row["lane"] = dict(units=[])                                 # A stale snapshot that shows nothing.
        member = {"x86-munin": ("ready", x86_hosts.records()[0], row, {})}
        self.assertEqual(x86_lane.unadopted(member, {}), {"x86-munin": [unit]})
        (next(self.batches()[0].parent.glob("*.result"), None) or (self.batches()[0].parent / "x86-munin.0.result")
         ).write_text("{}")
        self.assertEqual(x86_lane.unadopted(member, {}), {})         # Settled: no longer a reason.

    def test_F2_a_receipt_on_disk_is_judged_though_the_host_no_longer_answers(self):
        self.step()
        unit = self.sim.running()[0]
        batch = next(p.parent for p in self.batches())
        self.sim.finish(unit)
        (batch / "x86-munin.0.zip").write_bytes(self.sim.units[unit]["out"])
        self.sim.units.pop(unit)                     # The host's copy is gone and a poll finds nothing.
        self.step()
        self.assertEqual(len(self.accepted()), 1)

    def failure_batch(self, name, count, reason="ValueError", host="worker"):
        folder = self.root / name
        folder.mkdir()
        rows = {f"{host}.{i}": dict(task=f"{name}-{i}", key=f"k{i}") for i in range(count)}
        verdict = x86_lane.empty()
        verdict["failed"] = {w: [reason, "bad"] for w in rows}
        if reason == "verified":
            verdict.update(failed={}, accepted=["k0"], verified=["k0"])
        (folder / "plan").write_text(json.dumps(dict(assignments=rows)))
        (folder / "checked").write_text(json.dumps(verdict))
        return folder

    def test_F6_only_a_full_streak_since_the_last_verification_stops(self):
        old = self.failure_batch("old", job.FAIL_WINDOW)
        good = self.failure_batch("good", 1, "verified")
        recent = self.failure_batch("recent", job.FAIL_WINDOW - 1)
        self.assertFalse(x86_lane.whole_failed([old, good, recent]))
        self.assertTrue(x86_lane.whole_failed([old, good, recent, self.failure_batch("last", 1)]))

    def test_failed_retries_neither_count_nor_break_the_streak(self):
        def batch(name, task, reason="ValueError"):
            folder = self.failure_batch(name, 1, reason)
            plan = json.loads((folder / "plan").read_text())
            plan["assignments"]["worker.0"]["task"] = task
            (folder / "plan").write_text(json.dumps(plan))
            return folder
        doomed = [batch(f"r{n}-{t}", f"t{t}") for n in range(3) for t in range(6)]      # 18 failures of 6 tasks
        good = self.failure_batch("good", 1, "verified")
        self.assertFalse(x86_lane.whole_failed([good] + doomed))
        self.assertFalse(x86_lane.whole_failed([good] + doomed + [batch("n6", "t6")]))
        self.assertTrue(x86_lane.whole_failed([good] + doomed + [batch("m6", "t6b"), batch("m7", "t7b")]))

    def test_verified_results_allow_a_longer_streak_up_to_a_cap(self):
        ten, more = self.failure_batch("ten", 10), self.failure_batch("more", 22)
        self.assertTrue(x86_lane.whole_failed([ten], (), 32))
        self.assertFalse(x86_lane.whole_failed([ten], (), 62))
        self.assertFalse(x86_lane.whole_failed([ten, more], (), 5000))
        self.assertEqual([job.fail_limit(n) for n in (0, 32, 62, 512, 5000)], [8, 8, 15.5, 128, 128])

    def test_failures_known_from_an_earlier_request_neither_count_nor_break_the_streak(self):
        old = self.failure_batch("old", 130)
        known = {f"old-{i}" for i in range(130)}
        self.assertTrue(x86_lane.whole_failed([old], (), 5000))
        self.assertFalse(x86_lane.whole_failed([old], (), 0, known))
        new = self.failure_batch("new", job.FAIL_WINDOW - 1)
        self.assertFalse(x86_lane.whole_failed([new, old], (), 0, known))
        self.assertTrue(x86_lane.whole_failed([new, old, self.failure_batch("last", 1)], (), 0, known))

    def test_known_failures_leave_out_timeouts_missing_receipts_and_unsuited_hosts(self):
        origin = self.root / "origin"
        origin.mkdir()
        for name, reason, host in (("wave-0000", "ValueError", "worker"), ("wave-0001", "TimedOut", "worker"),
                                   ("wave-0002", "FileNotFoundError", "worker"), ("wave-0003", "ValueError", "other"),
                                   ("wave-0004", "verified", "worker")):
            self.failure_batch("origin/" + name, 2, reason, host)
        for plan in origin.glob("wave-*/plan"):         # failure_batch names the tasks after its folder's path
            plan.write_text(plan.read_text().replace("origin/", ""))
        (origin / "unsuited").write_text(json.dumps(dict(other=dict(failed=2))))
        spec = dict(target=dict(architecture="x86_64"), smoke=dict(task="wave-0000-0"),
                    tasks=[dict(id=f"wave-000{n}-{i}") for n in range(5) for i in range(2)])
        self.assertEqual(spool.stow.failures([("id", origin, {})], spec), ["wave-0000-1"])      # not the smoke task

    def check_skipped(self, skipped, unsuited=()):
        waves = [self.failure_batch("before", job.FAIL_WINDOW - 2), skipped, self.failure_batch("after", 1)]
        self.assertFalse(x86_lane.whole_failed(waves, unsuited))
        self.assertTrue(x86_lane.whole_failed(waves + [self.failure_batch("last", 1)], unsuited))

    def test_timeout_neither_counts_nor_breaks_the_streak(self):
        self.check_skipped(self.failure_batch("timeout", 1, "TimedOut"))

    def test_unsuited_failure_neither_counts_nor_breaks_the_streak(self):
        self.check_skipped(self.failure_batch("dropped", 2, host="other"), {"other"})

    def test_interrupted_batch_neither_counts_nor_breaks_the_streak(self):
        batch = self.failure_batch("interrupted", 2)
        (batch / "worker.0.preempted").touch()
        self.check_skipped(batch)

    def test_F9_a_changed_bundle_stops_the_old_units_too(self):
        self.step()
        unit = self.sim.running()[0]
        context = self.root / "jobs" / self.folder / "context"
        data = json.loads(context.read_bytes())
        context.write_text(json.dumps(dict(data, bundle="0" * 64)))
        self.assertEqual(x86_lane.drain(self.folder, NAME, route=self.route()), 0)
        self.assertEqual(self.sim.stopped, [unit])

    def test_F8_a_host_that_cannot_be_probed_is_not_admitted_and_nothing_raises(self):
        members = {"x86-munin": ("ready", x86_hosts.records()[0], dict(self.row(), boot="b"), {})}
        route = self.route()

        def broken(rec):
            raise OSError("ssh down")
        route.probe = broken
        with patch.object(x86, "state", return_value=members):
            result = route.audit(["x86-munin.0"], {"x86-munin.0": self.ids[0]})
        route.close()
        self.assertEqual(result[1], set())

    def test_F10_a_drain_rewrites_the_bookings_before_it_polls(self):
        self.step()
        order = []
        route = self.route()
        real_sync, real_poll = route.sync_reservations, route.poll
        route.sync_reservations = lambda: order.append("sync") or real_sync()
        route.poll = lambda *a, **k: order.append("poll") or real_poll(*a, **k)
        self.now[0] += 100
        x86_lane.drain(self.folder, NAME, route=route)
        self.assertEqual(order[0], "sync")

    def test_F4_a_short_fetch_does_not_lose_a_finished_receipt(self):
        self.to_two_running()
        self.finish_task(2)
        real, state = self.sim, {"n": 0}

        def flaky(rec, argv, timeout=60, token=None, conf=None, detach=None):
            if token is None and len(argv) > 6 and argv[5] == "fetch" and state["n"] == 0:
                state["n"] += 1
                return 0, b"short"
            return real(rec, argv, timeout, token, conf, detach)
        self.sim = rewrap(real, flaky)
        self.step()
        self.step()
        self.assertIn(self.ids[2], self.accepted_ids())
        self.assertEqual(self.attempts(2), 1)

    def test_F5_a_unit_that_never_started_costs_no_attempt(self):
        self.step()
        self.finish_task(0)
        real = self.sim

        def crashing(rec, argv, timeout=60, token=None, conf=None, detach=None):
            if token is not None and json.loads(argv[-1])["task"] == self.ids[1]:
                raise Crash
            return real(rec, argv, timeout, token, conf, detach)
        self.sim = rewrap(real, crashing)
        try:
            self.step()
        except Crash:
            pass
        self.sim = real
        x86_lane.MEMO.clear()
        for _ in range(5):
            self.step(advance=70)
        self.assertEqual(self.attempts(1), 0)

    def test_F6_two_timeouts_in_a_small_batch_do_not_end_the_request(self):
        self.to_two_running()
        for unit in list(self.sim.running()):
            row = self.sim.units[unit]["row"]
            self.sim.finish(unit, out=receipt(row, failure="ValueError", reason="Timeout"))
        self.step()
        self.step()

    def test_F6_two_invalid_receipts_in_a_batch_do_not_stop_dispatch(self):
        self.to_two_running()
        for unit in list(self.sim.running()):
            self.sim.finish(unit, out=b"not a receipt")
        self.assertIsNone(self.step())
        self.assertTrue(self.sim.running())

    def test_F7_open_batches_are_polled_together(self):
        self.to_two_running()
        self.finish_task(2)
        self.step()          # ids[3] in a third batch; batch 2 still open with the long task.
        real, sessions = self.sim, []

        def seen(rec, argv, timeout=60, token=None, conf=None, detach=None):
            return real(rec, argv, timeout, token, conf, detach)
        self.sim = rewrap(real, seen)
        entry = self.sim

        def counting(rec, argv, *args, **kw):
            if len(argv) > 4 and argv[4] == x86_lane.SWEEP and argv[6] == "poll":
                sessions.append(len(argv) - 8)
            return entry(rec, argv, *args, **kw)
        counting.__dict__.update(entry.__dict__)
        self.sim = counting
        self.step(advance=200)
        self.sim = real
        self.assertEqual(sessions, [2], "the units of the open batches were not asked about in one session")

    def test_F8_the_x86_lock_is_free_while_the_unlaunched_slots_are_judged(self):
        self.sim.start_reply = (x86.REFUSED, b"")
        seen = []
        real = x86_lane.finish

        def watching(*args, **kw):
            with x86.exclusive():       # BlockingIOError if the step still held the lock.
                seen.append(1)
            return real(*args, **kw)
        with patch.object(x86_lane, "finish", watching):
            self.step()
        self.assertTrue(seen)

    def test_F8_the_hosts_are_probed_together_and_the_bundle_is_hashed_once(self):
        x86_hosts.add("x86-gangleri", "gangleri.internal", "gbx86", "/k", 4, True, key=t86.key())
        x86_hosts.update("x86-gangleri", mem_budget=24576, max_tasks=2)
        x86.atomic(x86.base() / "managed" / "x86-gangleri.json", json.dumps(dict(bundles=[self.digest])))
        records = {r["name"]: r for r in x86_hosts.records()}
        members = {n: ("ready", records[n], dict(self.row(), boot="b"), {}) for n in records}
        live, peak, lock = [0], [0], threading.Lock()

        def probe(rec):
            with lock:
                live[0] += 1
                peak[0] = max(peak[0], live[0])
            time.sleep(0.1)
            with lock:
                live[0] -= 1
            return self.row()
        route = self.route()
        route.probe = probe
        with patch.object(x86, "state", return_value=members):
            _, admitted = route.audit(["x86-munin.0", "x86-gangleri.0"], {w: self.ids[0] for w in ("x86-munin.0", "x86-gangleri.0")})
        route.close()
        self.assertEqual(peak[0], 2)
        counted = []
        real = job.digest
        x86_general.Route(NAME, job.approved(NAME)[0], wait=0).close()      # Warms the digest caches.
        x86_lane.prepare(self.folder, NAME)
        with patch.object(job, "digest", lambda path: counted.append(path) or real(path)):
            x86_general.Route(NAME, job.approved(NAME)[0], wait=0)
            x86_general.Route(NAME, job.approved(NAME)[0], wait=0)
            x86_lane.prepare(self.folder, NAME)
            x86_lane.prepare(self.folder, NAME)
        self.assertEqual(len(counted), 0)       # Both were already hashed and the file has not changed.
        bundle = job.bundle_path(NAME, job.approved(NAME)[0])
        os.utime(bundle, ns=(1, 1))
        with patch.object(job, "digest", lambda path: counted.append(path) or real(path)):
            x86_lane.prepare(self.folder, NAME)
        self.assertEqual(len(counted), 1)       # The file changed: hashed again.

    def test_F9_units_of_another_pin_are_stopped_not_judged_under_the_new_spec(self):
        self.step()
        unit = self.sim.running()[0]
        context = self.root / "jobs" / self.folder / "context"
        data = json.loads(context.read_bytes())
        context.write_text(json.dumps(dict(data, manifest="0" * 64)))
        self.assertEqual(x86_lane.drain(self.folder, NAME, route=self.route()), 0)
        self.assertEqual(self.sim.stopped, [unit])
        self.assertEqual(x86_lane.inflight(), {})

    def test_F9_an_unreachable_verifier_defers_a_drain(self):
        self.step()
        with patch.object(job, "preflight", side_effect=RuntimeError("verifier down")):
            self.assertEqual(x86_lane.drain(self.folder, NAME, route=self.route()), 1)
        self.assertEqual((self.sim.stopped, len(x86_lane.inflight())), ([], 1))

    def test_F10_the_reservation_is_rewritten_before_anything_else_at_lane_start(self):
        self.step()
        order = []
        route = self.route()
        real_sync, real_poll = route.sync_reservations, route.poll
        route.sync_reservations = lambda: order.append("sync") or real_sync()
        route.poll = lambda *a, **k: order.append("poll") or real_poll(*a, **k)
        self.now[0] += 100
        x86_lane.submit({}, None, self.folder, NAME, route=route)
        self.assertEqual(order[0], "sync")

    def test_C1_a_receipt_for_another_task_is_not_credited(self):
        self.to_two_running()
        a, b = self.sim.running()
        ta, tb = self.sim.task_of(a), self.sim.task_of(b)
        self.sim.finish(a, out=receipt(self.sim.units[b]["row"]))
        self.step()
        self.assertNotIn(job.key(ta), set(self.accepted()))
        self.assertNotIn(job.key(tb), set(self.accepted()))


class ScratchReason(Lane):
    """A scratch ending (the launcher's status 73, no receipt) gets the launcher's own reason from the host's
    journal, through the probe, without touching the worker files."""
    cap = 2

    def answer(self, entries=None, readable=True, error="", fail=None):
        calls = []

        def remote(rec, argv, stdin=b"", timeout=60, **kw):
            calls.append((argv, stdin))
            if fail:
                raise fail
            return 0, json.dumps(dict(readable=readable, error=error, entries=entries or [])).encode()
        return calls, patch.object(x86, "remote", remote)

    def kill(self):
        self.step()
        unit = self.sim.running()[0]
        self.sim.finish(unit, rc=x86_general.SCRATCH_EXCEEDED, out=b"")
        return unit

    def record(self, unit):
        batch = next(p.parent for p in self.batches())
        return json.loads((batch / "x86-munin.0.scratch").read_bytes())

    def test_the_launchers_reason_is_kept_beside_the_batch(self):
        self.step()
        unit = self.sim.running()[0]
        entries = [dict(unit=unit, utc=1.0, message="x86 slot refused: work/ exceeded scratch_mib + output_mib "
                                                    "(3221225472 bytes used, limit 1048576 bytes); the run was killed"),
                   dict(unit="greybeard-x86-slot-other", utc=2.0, message="exceeded scratch_mib elsewhere")]
        calls, patcher = self.answer(entries)
        self.sim.finish(unit, rc=x86_general.SCRATCH_EXCEEDED, out=b"")
        with patcher:
            self.step()
        record = self.record(unit)
        self.assertEqual((record["unit"], record["host"], record["readable"]), (unit, "x86-munin", True))
        self.assertEqual(len(record["entries"]), 1)                          # Only this unit's line.
        self.assertIn("3221225472 bytes used", record["entries"][0]["message"])
        argv, stdin = calls[0]
        self.assertEqual(argv[-2:], ["--scratch-kills", unit])
        self.assertEqual(stdin, (Path(x86_lane.__file__).resolve().parent / "x86_probe.py").read_bytes())
        batch = next(p.parent for p in self.batches())
        self.assertEqual(json.loads((batch / "x86-munin.0.outcome").read_bytes()), "scratch")

    def test_an_unreadable_journal_is_recorded_as_such(self):
        self.step()
        unit = self.sim.running()[0]
        calls, patcher = self.answer(readable=False, error="No journal files were opened due to insufficient permissions.")
        self.sim.finish(unit, rc=x86_general.SCRATCH_EXCEEDED, out=b"")
        with patcher:
            self.step()
        record = self.record(unit)
        self.assertFalse(record["readable"])
        self.assertIn("insufficient permissions", record["error"])
        self.assertEqual(record["entries"], [])

    def test_a_host_that_cannot_answer_never_stops_the_step(self):
        self.step()
        unit = self.sim.running()[0]
        calls, patcher = self.answer(fail=OSError("down"))
        self.sim.finish(unit, rc=x86_general.SCRATCH_EXCEEDED, out=b"")
        with patcher:
            self.step()
        record = self.record(unit)
        self.assertEqual((record["readable"], record["error"]), (False, "OSError"))
        self.assertEqual(len(self.accepted()), 0)

    def test_an_ordinary_ending_asks_the_host_nothing(self):
        self.step()
        calls, patcher = self.answer()
        self.finish_task(0)
        with patcher:
            self.step()
        self.assertEqual(calls, [])
        self.assertFalse(list(self.root.glob("jobs/*/wave-*/*.scratch")))

    def test_a_failed_probe_is_not_read_as_an_answer(self):
        self.step()
        unit = self.sim.running()[0]
        self.sim.finish(unit, rc=x86_general.SCRATCH_EXCEEDED, out=b"")
        good = json.dumps(dict(readable=True, entries=[dict(unit=unit, utc=1.0, message="exceeded scratch_mib")])).encode()
        with patch.object(x86, "remote", lambda rec, argv, stdin=b"", timeout=60, **kw: (1, good)):
            self.step()
        record = self.record(unit)
        self.assertEqual((record["readable"], record["entries"], record["error"]), (False, [], "probe exit 1"))

    def test_a_malformed_answer_is_recorded_not_raised(self):
        self.step()
        unit = self.sim.running()[0]
        self.sim.finish(unit, rc=x86_general.SCRATCH_EXCEEDED, out=b"")
        with patch.object(x86, "remote", lambda rec, argv, stdin=b"", timeout=60, **kw: (0, b"not json")):
            self.step()
        self.assertFalse(self.record(unit)["readable"])


class ScratchKills(unittest.TestCase):
    """x86_probe.scratch_kills(): the last launcher lines in the slot account's own journal."""

    def run_with(self, stdout="", returncode=0, stderr="", error=None, **kw):
        calls = []

        def fake(args, **options):
            calls.append(args)
            if error:
                raise error
            return subprocess.CompletedProcess(args, returncode, stdout, stderr)
        with patch.object(x86_probe.subprocess, "run", fake):
            return x86_probe.scratch_kills(**kw), calls

    @staticmethod
    def line(message, unit="greybeard-x86-slot-gabc-munin-0-111111.service", stamp=1_700_000_000_000_000):
        return json.dumps({"MESSAGE": message, "_SYSTEMD_USER_UNIT": unit, "__REALTIME_TIMESTAMP": str(stamp)})

    def test_only_the_launchers_scratch_lines_come_back_with_their_units(self):
        out = "\n".join([self.line("something else"),
                         self.line("x86 slot refused: work/ exceeded scratch_mib + output_mib (5 bytes used, limit 4 bytes)"),
                         self.line("exceeded scratch_mib again", unit="greybeard-x86-slot-gdef-gangleri-1-222222.service")])
        found, calls = self.run_with(out)
        self.assertTrue(found["readable"])
        self.assertEqual([e["unit"] for e in found["entries"]],
                         ["greybeard-x86-slot-gabc-munin-0-111111", "greybeard-x86-slot-gdef-gangleri-1-222222"])
        self.assertEqual(found["entries"][0]["utc"], 1_700_000_000.0)
        self.assertIn("5 bytes used", found["entries"][0]["message"])
        self.assertEqual(calls[0][:3], ["/usr/bin/journalctl", "--user", "--no-pager"])

    def test_only_the_last_few_are_kept(self):
        out = "\n".join(self.line("exceeded scratch_mib %d" % i) for i in range(9))
        found, _ = self.run_with(out, keep=3)
        self.assertEqual([e["message"][-1] for e in found["entries"]], ["6", "7", "8"])
        found, _ = self.run_with(out)
        self.assertEqual(len(found["entries"]), 5)

    def test_a_unit_narrows_the_read_to_that_unit(self):
        _, calls = self.run_with("", unit="greybeard-x86-slot-gabc-munin-0-111111")
        self.assertIn("_SYSTEMD_USER_UNIT=greybeard-x86-slot-gabc-munin-0-111111.service", calls[0])
        _, calls = self.run_with("")
        self.assertFalse([a for a in calls[0] if a.startswith("_SYSTEMD_USER_UNIT")])

    def test_a_journal_that_cannot_be_read_says_why(self):
        found, _ = self.run_with(returncode=1, stderr="No journal files were opened due to insufficient permissions.")
        self.assertEqual((found["readable"], found["entries"]), (False, []))
        self.assertIn("insufficient permissions", found["error"])
        found, _ = self.run_with(returncode=1)
        self.assertEqual(found["error"], "exit 1")
        found, _ = self.run_with(error=subprocess.TimeoutExpired("journalctl", 15))
        self.assertEqual((found["readable"], found["error"]), (False, "TimeoutExpired"))
        found, _ = self.run_with(error=FileNotFoundError())
        self.assertFalse(found["readable"])

    def test_malformed_lines_are_skipped(self):
        out = "\n".join(["{", self.line("exceeded scratch_mib ok"), json.dumps({"MESSAGE": [1, 2]}),
                         json.dumps({"MESSAGE": "exceeded scratch_mib", "__REALTIME_TIMESTAMP": "x"})])
        found, _ = self.run_with(out)
        self.assertEqual(len(found["entries"]), 1)

    def test_the_command_line_mode_prints_just_the_journal_answer(self):
        done = subprocess.run([sys.executable, "-I", "-B", str(Path(x86_probe.__file__)), "--scratch-kills",
                               "not-a-slot-name"], capture_output=True, text=True, env=dict(PATH="/usr/bin:/bin"))
        self.assertEqual(done.returncode, 0, done.stderr)
        answer = json.loads(done.stdout)
        self.assertIn("readable", answer)
        self.assertIsInstance(answer["entries"], list)

    def test_the_mode_passes_only_a_slot_unit_name_on(self):
        with patch.object(x86_probe, "scratch_kills", return_value={}) as kills:
            x86_probe.kills_mode(["greybeard-x86-slot-gabc-munin-0-111111"])
            x86_probe.kills_mode(["sshd.service"])
            x86_probe.kills_mode([])
        self.assertEqual([c.args for c in kills.call_args_list],
                         [("greybeard-x86-slot-gabc-munin-0-111111",), (None,), (None,)])

    def test_only_a_slot_unit_name_narrows_the_read(self):
        self.assertTrue(x86_probe.UNIT_NAME.fullmatch("greybeard-x86-slot-gabc-munin-0-111111"))
        self.assertFalse(x86_probe.UNIT_NAME.fullmatch("sshd.service; rm"))
        self.assertFalse(x86_probe.UNIT_NAME.fullmatch("greybeard-x86-slot-g1.service"))


class ProbeVouching(unittest.TestCase):
    """x86_probe.lane_units, relay_of and scan: what the probe vouches for."""

    UNIT = "greybeard-x86-slot-g0123456789ab-munin-0-abcdef"

    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.long = Path(area.name)
        p = patch.object(x86_probe, "RELAY_DIR", self.long)
        p.start()
        self.addCleanup(p.stop)

    def relay(self, unit=UNIT):
        (self.long / (unit + ".out.part")).write_bytes(b"")

    def test_a_running_unit_with_the_relay_file_and_the_lane_name_is_vouched(self):
        self.relay()
        self.assertEqual(x86_probe.lane_units({self.UNIT + ".service"}), {self.UNIT})

    def test_a_retry_unit_is_vouched(self):
        self.relay(self.UNIT + "-r")
        self.assertEqual(x86_probe.lane_units({self.UNIT + "-r.service"}), {self.UNIT + "-r"})

    def test_a_unit_with_no_relay_file_is_not(self):
        self.assertEqual(x86_probe.lane_units({self.UNIT + ".service"}), set())

    def test_a_unit_that_is_not_named_like_the_lanes_is_not(self):
        for name in ("greybeard-x86-slot-smoke-abc-def-1234.service", "greybeard-x86-slot-g0123.service",
                     "greybeard-x86-slot-g0123456789ab-munin-0-abcdef-x.service", "evil.service",
                     "greybeard-x86-slot-g0123456789ab-munin-0-ABCDEF.service", self.UNIT):
            unit = name[:-len(".service")] if name.endswith(".service") else name
            self.relay(unit) if len(unit) < 200 else None
            with self.subTest(name):
                self.assertEqual(x86_probe.lane_units({name}), set())

    def processes(self, tables, argv):
        uid = str(os.getuid())
        manager = "0::/user.slice/user-%s.slice/user@%s.service/" % (uid, uid)
        files = {"/proc/self/cgroup": "0::/user.slice/user-%s.slice/session-1.scope" % uid}
        for pid, group in tables.items():
            files["/proc/%s/cgroup" % pid] = group
            files["/proc/%s/status" % pid] = "Name:\tx\nUid:\t%s\t%s\t%s\t%s\n" % ((uid,) * 4)
        real = Path.read_bytes
        cmd = {"/proc/%s/cmdline" % pid: b"\0".join(w.encode() for w in words) for pid, words in argv.items()}

        def read_bytes(path):
            if str(path) in cmd:
                return cmd[str(path)]
            return real(path)
        lane = {self.UNIT}
        with patch.object(x86_probe.os, "listdir", return_value=list(tables)), \
                patch.object(x86_probe, "read", lambda path: files.get(str(path), "")), \
                patch.object(Path, "read_bytes", read_bytes):
            return x86_probe.scan(lane), x86_probe.processes(lane)

    def scope(self, n):
        return "0::/user.slice/user-%s.slice/session-%s.scope" % (os.getuid(), n)

    def test_a_scope_of_only_the_relay_and_its_client_is_the_lanes(self):
        got, found = self.processes({"5": self.scope(9), "6": self.scope(9)},
                                    {"5": ["python3", "-I", "x", "--detach", self.UNIT],
                                     "6": ["systemd-run", "--user", "--unit=" + self.UNIT, "--", "x"]})
        self.assertEqual((got, found), ((set(), {"session-9.scope"}), []))

    def test_one_foreign_process_in_the_scope_keeps_it_foreign(self):
        got, found = self.processes({"5": self.scope(9), "6": self.scope(9)},
                                    {"5": ["python3", "--detach", self.UNIT], "6": ["bash", "-i"]})
        self.assertEqual((got, found), (({"session-9.scope"}, set()), ["session-9.scope"]))

    def test_a_process_naming_a_unit_the_probe_does_not_vouch_for_is_foreign(self):
        got, found = self.processes({"5": self.scope(9)},
                                    {"5": ["python3", "--detach", "greybeard-x86-slot-gffffffffffff-x-0-aaaaaa"]})
        self.assertEqual(found, ["session-9.scope"])

    def test_a_client_naming_another_unit_is_foreign(self):
        got, found = self.processes({"5": self.scope(9)},
                                    {"5": ["systemd-run", "--user", "--unit=greybeard-x86-slot-gffffffffffff-x-0-aaaaaa", "--", "x"]})
        self.assertEqual(found, ["session-9.scope"])

    def test_the_probe_row_reports_the_lanes_units_apart_from_the_running_count(self):
        self.relay()
        foreign = "greybeard-x86-slot-smoke-abcdef-1234.service"
        listing = "%s.service loaded active running slot\n%s loaded active running slot\n" % (self.UNIT, foreign)

        def query(*args):
            return listing if "list-units" in args and "--type=service,scope" in args else ""
        with patch.object(x86_probe, "query", query), \
                patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "")), \
                patch.object(x86_probe, "scan", return_value=(set(), {"session-9.scope"})):
            row = x86_probe.probe()
        self.assertEqual(row["running"], 1)             # The foreign unit still counts.
        self.assertEqual(row["lane"], dict(units=[self.UNIT], scopes=["session-9.scope"]))

    def test_an_unreadable_process_is_foreign(self):
        got, found = self.processes({"5": self.scope(9)}, {})
        self.assertEqual(found, ["session-9.scope"])

    def test_with_no_lane_units_every_group_is_foreign_as_before(self):
        uid = str(os.getuid())
        files = {"/proc/self/cgroup": "0::/user.slice/s.scope", "/proc/5/cgroup": self.scope(9),
                 "/proc/5/status": "Uid:\t%s\t%s\t%s\t%s\n" % ((uid,) * 4)}
        with patch.object(x86_probe.os, "listdir", return_value=["5"]), \
                patch.object(x86_probe, "read", lambda path: files.get(str(path), "")):
            self.assertEqual(x86_probe.processes(), ["session-9.scope"])
            self.assertEqual(x86_probe.scan(frozenset()), ({"session-9.scope"}, set()))


if __name__ == "__main__":
    unittest.main()
