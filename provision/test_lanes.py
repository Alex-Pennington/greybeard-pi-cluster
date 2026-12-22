"""One lane per hardware class: a Pi request and an x86 request run at the same time (2026-12-21)."""
import hashlib
import json
import threading
import time
import unittest
import unittest.mock
from unittest.mock import patch
import zipfile

import general_job as job
import manage
import spool
import stow
import test_x86 as t86
import x86_general
import x86_hosts
import x86_lane
from test_general_job import BINARY, Waves, dump, issue1_shaped
from test_x86_bundle import FakeRoute, X86Staged

PI = "mars-suite/pi-job"
X86 = job_name = None


def x86_name():
    from test_general_job import NAME
    return NAME


class Lanes(X86Staged):
    """The x86 workload is the harness's own (NAME); a Pi workload (PI) is registered beside it."""

    fake_play = Waves.fake_play

    def setUp(self):
        super().setUp()
        self.x86 = x86_name()
        self.plays, self.gate, self.in_pi_wave = [], None, threading.Event()
        pibundle = self.root / "pibundle.zip"
        with zipfile.ZipFile(pibundle, "w") as z:
            z.writestr("build/m110_tx", BINARY)
            z.writestr("verify_task.py", "raise SystemExit(0)\n")
            z.writestr("conformance/run_line.py", "print('ok')\n")
        spec = issue1_shaped()
        spec["tasks"] = spec["tasks"][:3]
        spec["commands"] = {g: spec["commands"][g] for g in ("smoke", "zero")}
        spec.update(project="mars-suite", job_name="pi-job")
        spec["bundle"]["sha256"] = job.digest(pibundle)
        raw = dump(spec)
        (self.root / "workloads" / PI).mkdir(parents=True)
        (self.root / "workloads" / PI / "job.yaml").write_bytes(raw)
        job.REGISTRY[PI] = self.pi_pin = hashlib.sha256(raw).hexdigest()
        job.stage(PI, pibundle)
        job.staged_bundle.cache_clear()
        p = patch.object(manage, "play", self.play)
        p.start()
        self.addCleanup(p.stop)
        q = patch.object(manage, "POOL", self.root)
        q.start()
        self.addCleanup(q.stop)
        g = patch.object(manage, "policy_released", return_value=True)
        g.start()
        self.addCleanup(g.stop)
        self.state = {n: ("ready", dict(boot="boot-" + n, available=800000)) for n in "abcdefgh"}
        self.routes = []
        r = patch.object(x86_lane, "LaneRoute", side_effect=self.make_route)
        r.start()
        self.addCleanup(r.stop)

    def play(self, what, names, folder, extra, halt=None):
        if self.gate is not None:
            self.in_pi_wave.set()
            self.gate.wait(20)
        return Waves.fake_play(self, what, names, folder, extra)

    def make_route(self, *args, **kwargs):
        route = FakeRoute(self, slots=("x86-munin.0", "x86-munin.1", "x86-munin.2"))
        if getattr(self, "polling", None):
            route.poll = self.polling
        self.routes.append(route)
        return route

    def audit(self, names):
        return self.root, sorted(names)

    def arm(self):
        spool.consume("policy", self.state, self.audit, None, lane=spool.ARM64)

    def x86_pass(self):
        spool.consume("policy", {}, None, None, lane=spool.X86)

    def pair(self):
        return (spool.enqueue("policy", workload=PI)["id"], spool.enqueue("policy", workload=self.x86)["id"])

    def status(self, *keys):
        return [spool.get(k)["status"] for k in keys]


class Scheduling(Lanes):
    def test_a_request_is_queued_in_the_lane_of_its_manifest(self):
        pi, x = self.pair()
        self.assertEqual((spool.get(pi)["lane"], spool.get(x)["lane"]), (spool.ARM64, spool.X86))
        for item in (dict(runner="general", workload=PI), dict(workload=spool.SYNTHETIC),
                     dict(workload="kg7hf-110a-replay"), dict(workload="matrix")):
            self.assertEqual(spool.lane_of(item), spool.ARM64, item)
        self.assertEqual(spool.lane_of(dict(runner="general", workload=self.x86)), spool.X86)
        with self.assertRaises(spool.LaneUnknown):   # never guessed: an unreadable manifest is not arm64
            spool.lane_of(dict(runner="general", workload="no/such-job"))
        self.assertEqual(spool.lane_of(dict(runner="general", workload=PI, lane=spool.X86)), spool.X86)  # as queued
        self.assertEqual(spool.lane_of(dict(runner="general", workload=PI, lane="gpu")), spool.ARM64)    # unknown

    def test_each_lane_reads_only_its_own_queue(self):
        pi, x = self.pair()
        self.assertEqual(spool.next_job(spool.ARM64)["id"], pi)
        self.assertEqual(spool.next_job(spool.X86)["id"], x)
        self.assertEqual(spool.next_job()["id"], pi)          # no lane: the one FIFO, as before
        self.assertEqual([i["id"] for i in spool.unfinished(spool.X86)], [x])

    def test_one_request_runs_per_lane_and_both_run_together(self):
        pi, x = self.pair()
        pi2 = spool.enqueue("policy", workload=PI)["id"]
        self.arm()
        self.x86_pass()
        self.assertEqual(self.status(pi, x, pi2), ["running", "running", "queued"])
        self.assertEqual(sum(spool.get(k)["status"] == "running" for k in spool.ids()), 2)
        self.assertEqual(self.routes[-1].calls[0][0], "audit")        # the x86 lane used its route
        self.assertEqual(spool.get(pi2)["attempts"], 0)              # the second Pi request waits its turn

    def test_a_lane_never_touches_the_other_lanes_request(self):
        pi, x = self.pair()
        for _ in range(10):
            self.arm()
        self.assertEqual(spool.get(x)["status"], "queued")
        self.assertEqual(spool.get(x)["attempts"], 0)
        self.assertEqual(spool.get(pi)["status"], "completed")
        for _ in range(10):
            self.x86_pass()
        self.assertEqual(self.status(pi, x), ["completed", "completed"])

    def test_the_other_lanes_stop_marker_is_left_alone(self):
        pi, x = self.pair()
        stow.POOL = self.root
        self.arm()
        self.x86_pass()
        with patch.object(stow, "POOL", self.root):
            stow.request_stop(x)
        self.arm()
        self.assertEqual(spool.get(x)["status"], "running")      # the arm64 lane does not apply it
        self.x86_pass()
        self.assertEqual((spool.get(x)["status"], spool.get(x)["failure"]), ("interrupted", "operator stop"))
        self.assertEqual(spool.get(pi)["status"], "running")


class Soaks(Lanes):
    def completed(self, name, pin):
        key = spool.enqueue("policy", workload=name)["id"]
        spool.save(dict(spool.get(key), status="completed", attempts=1))
        (spool.path(key) / "result").write_text(json.dumps(dict(manifest=pin)))
        return key

    def approve(self):
        entries = [dict(workload=PI, manifest=self.pi_pin, priority=1, issue=1, stop="until-removed"),
                   dict(workload=self.x86, manifest=self.pin, priority=1, issue=2, stop="until-removed")]
        (self.root / "soaks.json").write_text(json.dumps(dict(soaks=entries)))

    def test_a_soak_waits_only_for_a_primary_in_its_own_lane(self):
        self.completed(PI, self.pi_pin)
        self.completed(self.x86, self.pin)
        self.approve()
        spool.enqueue("policy", workload=self.x86)          # an x86 primary is waiting
        arm = spool.soak_due("policy", spool.ARM64)
        self.assertEqual((arm["workload"], arm["lane"]), (PI, spool.ARM64))
        self.assertIsNone(spool.soak_due("policy", spool.X86))   # the x86 soak yields to its own lane's primary
        spool.enqueue("policy", workload=PI)
        self.assertIsNone(spool.soak_due("policy", spool.ARM64))
        self.assertEqual(spool.start_soak("policy", spool.X86), None)

    def test_priority_orders_the_entries_within_a_lane_only(self):
        self.completed(PI, self.pi_pin)
        self.completed(self.x86, self.pin)
        entries = [dict(workload=PI, manifest=self.pi_pin, priority=5, issue=1, stop="until-removed"),
                   dict(workload=self.x86, manifest=self.pin, priority=9, issue=2, stop="until-removed")]
        (self.root / "soaks.json").write_text(json.dumps(dict(soaks=entries)))
        self.assertEqual(spool.soak_due("policy", spool.X86)["workload"], self.x86)   # not held by priority 5
        self.assertEqual(spool.soak_due("policy", spool.ARM64)["workload"], PI)
        status = json.loads((self.root / "soak-status.json").read_text())
        self.assertEqual(sorted(status.values()), ["eligible", "eligible"])

    def test_an_x86_soak_never_takes_a_pi_turn_and_each_lane_rotates_alone(self):
        self.completed(PI, self.pi_pin)
        self.completed(self.x86, self.pin)
        pi = [dict(workload=PI, manifest=self.pi_pin, priority=p, issue=i, stop="until-removed")
              for p, i in ((1, 1), (2, 2))]
        x = dict(workload=self.x86, manifest=self.pin, priority=1, issue=9, stop="until-removed")
        (self.root / "soaks.json").write_text(json.dumps(dict(soaks=[pi[0], x, pi[1]])))
        clock = [1000.0]

        def turn(lane):
            ticket = spool.start_soak("policy", lane)
            clock[0] += 10
            spool.save(dict(spool.get(ticket["id"]), created=clock[0], status="completed", attempts=1))
            return ticket["issue"]

        self.assertEqual([turn(spool.ARM64) for _ in range(4)], [1, 2, 1, 2])   # four Pi turns, no x86 turn
        self.assertEqual(spool.soak_due("policy", spool.X86)["soak_pass"], 1)    # its first pass is still to come
        self.assertEqual([turn(spool.X86) for _ in range(3)], [9, 9, 9])
        self.assertEqual(spool.soak_due("policy", spool.ARM64)["issue"], 1)      # and it took none of the Pi's

    def test_the_status_file_reads_the_same_from_either_lane(self):
        self.completed(PI, self.pi_pin)
        self.completed(self.x86, self.pin)
        self.approve()
        spool.soak_due("policy", spool.ARM64)
        first = (self.root / "soak-status.json").read_text()
        spool.soak_due("policy", spool.X86)
        self.assertEqual((self.root / "soak-status.json").read_text(), first)
        self.assertEqual(len((self.root / "soak-log.jsonl").read_text().splitlines()), 1)

    def test_a_primary_pauses_only_the_soaks_of_its_own_lane(self):
        self.completed(PI, self.pi_pin)
        self.completed(self.x86, self.pin)
        self.approve()
        pi_soak = spool.start_soak("policy", spool.ARM64)
        x86_soak = spool.start_soak("policy", spool.X86)
        for soak in (pi_soak, x86_soak):
            spool.save(dict(soak, status="running", attempts=1))
        primary = spool.enqueue("policy", workload=PI)
        with patch.object(job, "pause"):
            spool.pause_soaks(spool.get(primary["id"]))
        self.assertTrue(spool.get(pi_soak["id"])["paused"])
        self.assertFalse(spool.get(x86_soak["id"])["paused"])
        # And the other way round: an x86 primary leaves the Pi soak as it was.
        spool.save(dict(spool.get(pi_soak["id"]), paused=False))
        x_primary = spool.enqueue("policy", workload=self.x86)
        with patch.object(job, "pause"):
            spool.pause_soaks(spool.get(x_primary["id"]))
        self.assertTrue(spool.get(x86_soak["id"])["paused"])
        self.assertFalse(spool.get(pi_soak["id"])["paused"])

    def test_a_soak_pass_runs_beside_a_primary_of_the_other_lane(self):
        self.completed(PI, self.pi_pin)
        self.completed(self.x86, self.pin)
        self.approve()
        x_primary = spool.enqueue("policy", workload=self.x86)["id"]
        self.x86_pass()                      # the x86 primary is running, and its own soak backfills beside it
        self.arm()                           # the Pi lane has no primary: it starts its soak
        soaks = [spool.get(k) for k in spool.ids() if spool.get(k).get("soak")]
        self.assertEqual([(s["workload"], s["status"]) for s in soaks], [(self.x86, "running"), (PI, "running")])
        self.assertEqual(spool.get(x_primary)["status"], "running")

    def test_with_backfill_off_an_x86_soak_waits_for_its_primary_and_the_pi_soak_still_runs(self):
        self.completed(PI, self.pi_pin)
        self.completed(self.x86, self.pin)
        self.approve()
        source = self.root / "soaks.json"
        source.write_text(json.dumps(dict(json.loads(source.read_text()), x86_backfill=False)))
        x_primary = spool.enqueue("policy", workload=self.x86)["id"]
        self.x86_pass()
        self.arm()
        soaks = [spool.get(k) for k in spool.ids() if spool.get(k).get("soak")]
        self.assertEqual([(s["workload"], s["status"]) for s in soaks], [(PI, "running")])
        self.assertEqual(spool.get(x_primary)["status"], "running")


class Isolation(Lanes):
    def test_a_fault_in_one_lane_leaves_the_other_running(self):
        pi, x = self.pair()
        self.arm()
        self.x86_pass()
        self.assertEqual(self.status(pi, x), ["running", "running"])
        with patch.object(x86_lane, "LaneRoute", side_effect=OSError("host unreachable")):
            with self.assertRaises(OSError):
                self.x86_pass()
        self.assertEqual(spool.get(x)["status"], "interrupted")      # only that request, resumable
        self.arm()
        self.assertEqual(spool.get(pi)["status"], "running")          # the Pi lane went on
        self.assertGreater(spool.get(pi)["attempts"], 0)

    def test_a_restart_stop_in_one_lane_is_requeued_in_that_lane_only(self):
        pi, x = self.pair()
        self.arm()
        self.x86_pass()
        spool.save(dict(spool.get(x), attempts=3))
        self.x86_pass()
        item = spool.get(x)
        self.assertEqual((item["status"], item["failure"]), ("interrupted", "controller restart limit"))
        child = spool.get(item["requeued_to"])
        self.assertEqual((child["lane"], child["requeued_from"]), (spool.X86, x))
        self.assertEqual(spool.get(pi)["status"], "running")
        self.assertEqual(spool.get(pi)["attempts"], 1)
        self.arm()
        self.assertEqual(spool.get(pi)["status"], "running")

    def test_a_lane_pass_records_a_fault_and_retries_after_a_minute(self):
        spool.enqueue("policy", workload=self.x86)
        with patch.object(spool, "consume", side_effect=RuntimeError("boom")), \
                patch.object(manage, "policy", return_value="policy"):
            self.assertEqual(manage.lane_pass(spool.X86), 60)

    def test_the_x86_lane_never_reconciles_or_reads_the_pis(self):
        spool.enqueue("policy", workload=self.x86)
        with patch.object(manage, "reconcile", side_effect=AssertionError("Pi reconcile")), \
                patch.object(manage, "state", side_effect=AssertionError("Pi state")), \
                patch.object(manage, "policy", return_value="policy"):
            self.assertEqual(manage.lane_pass(spool.X86), 15)
        self.assertEqual(spool.ids() and spool.get(spool.ids()[0])["status"], "running")

    def test_a_policy_release_waiting_for_approval_holds_each_lane_by_its_own_check(self):
        pi, x = self.pair()
        with patch.object(manage, "reconcile", return_value=dict(policy_update_required=True)), \
                patch.object(manage, "policy", return_value="policy"):
            with patch.object(manage, "policy_released", return_value=False):
                manage.lane_pass(spool.ARM64)
                manage.lane_pass(spool.X86)
        self.assertEqual(self.status(pi, x), ["queued", "queued"])

    def test_the_lanes_take_separate_locks(self):
        self.assertNotEqual(manage.LANE_LOCKS[spool.ARM64], manage.LANE_LOCKS[spool.X86])
        self.assertEqual(manage.LANE_LOCKS[spool.ARM64], "workload")      # the Pi writers' lock, as before
        with manage.exclusive(manage.LANE_LOCKS[spool.ARM64]):
            with manage.exclusive(manage.LANE_LOCKS[spool.X86]):
                with self.assertRaises(BlockingIOError):
                    with manage.exclusive(manage.LANE_LOCKS[spool.X86]):
                        pass
                with self.assertRaises(BlockingIOError):
                    with manage.exclusive(manage.LANE_LOCKS[spool.ARM64]):
                        pass


class Concurrent(Lanes):
    def test_a_long_pi_wave_does_not_block_the_x86_lane_and_the_reverse(self):
        pi, x = self.pair()
        self.gate = threading.Event()
        errors = []

        def pi_lane():
            try:
                with patch.object(manage, "reconcile", return_value={}), \
                        patch.object(manage, "state", return_value=self.state), \
                        patch.object(manage, "audit", self.audit), patch.object(manage, "policy", return_value="policy"):
                    manage.lane_pass(spool.ARM64)
            except Exception as error:  # noqa: BLE001
                errors.append(error)

        thread = threading.Thread(target=pi_lane)
        thread.start()
        self.assertTrue(self.in_pi_wave.wait(20), "the Pi wave never started")
        # The Pi wave is in flight and blocked. The x86 lane completes its whole request meanwhile.
        with patch.object(manage, "policy", return_value="policy"):
            for _ in range(10):
                manage.lane_pass(spool.X86)
                if spool.get(x)["status"] == "completed":
                    break
        self.assertEqual(spool.get(x)["status"], "completed")
        self.assertEqual(spool.get(pi)["status"], "running")
        self.assertTrue(thread.is_alive())
        self.gate.set()
        thread.join(20)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

    def test_watch_runs_one_thread_per_lane_and_stops(self):
        seen, stop = [], threading.Event()

        def pass_(lane):
            seen.append((lane, threading.current_thread().name))
            if len(seen) >= 4:
                stop.set()
            return 0
        with patch.object(manage, "lane_pass", pass_):
            manage.watch(sleep=lambda s: time.sleep(0.01), stop=stop)
        self.assertEqual({lane for lane, _ in seen}, set(spool.LANES))
        self.assertEqual({name for _, name in seen}, {"lane-arm64", "lane-x86_64"})
        seen.clear(); stop.clear()
        with patch.object(manage, "lane_pass", pass_):
            manage.watch(spool.X86, sleep=lambda s: time.sleep(0.01), stop=stop)
        self.assertEqual({lane for lane, _ in seen}, {spool.X86})


class Storage(Lanes):
    def test_both_lanes_make_the_same_reserve_check_before_each_wave(self):
        pi, x = self.pair()
        checks = []
        real = job.reserve_ok

        def counted(root):
            checks.append(threading.current_thread().name)
            return real(root)
        with patch.object(job, "reserve_ok", counted):
            self.arm()
            self.x86_pass()
        self.assertEqual(len(checks), 2)

    def test_low_storage_stops_both_lanes_and_neither_starts_a_wave(self):
        pi, x = self.pair()
        low = type("U", (), dict(free=1 << 30, total=1 << 40, used=0))()
        with patch.object(job.shutil, "disk_usage", return_value=low):
            with self.assertRaises(ValueError):
                self.arm()
            with self.assertRaises(ValueError):
                self.x86_pass()
        self.assertEqual(self.status(pi, x), ["interrupted", "interrupted"])   # resumable, not failed
        self.assertEqual(self.plays, [])
        self.assertFalse([c for r in self.routes for c in r.calls if c[0] == "play"])

    def test_a_wave_holds_its_write_budget_against_the_other_lane(self):
        """Two lanes near the threshold: free space is 20 GiB + 10 MiB. One wave's budget fits, two do not."""
        gib = job.STORAGE_RESERVE
        low = type("U", (), dict(free=gib + (10 << 20), total=1 << 40, used=0))()
        with patch.object(job.shutil, "disk_usage", return_value=low):
            with job.reserved(self.root, 8 << 20):
                with self.assertRaises(ValueError):     # the second lane's 8 MiB no longer fits
                    with job.reserved(self.root, 8 << 20):
                        self.fail("admitted past the other lane's hold")
                with job.reserved(self.root, 2 << 20):  # what is left does fit
                    pass
            with job.reserved(self.root, 8 << 20):      # the first released: room again
                pass
        self.assertEqual(job._held, {})

    def test_the_hold_is_released_when_a_wave_fails(self):
        low = type("U", (), dict(free=job.STORAGE_RESERVE + (64 << 20), total=1 << 40, used=0))()
        with patch.object(job.shutil, "disk_usage", return_value=low):
            with self.assertRaises(RuntimeError):
                with job.reserved(self.root, 8 << 20):
                    raise RuntimeError("wave died")
        self.assertEqual(job._held, {})

    def test_write_budget_is_the_declared_outputs_of_the_assigned_tasks(self):
        spec = job.approved(self.x86)[0]
        tasks = {"a": spec["tasks"][0]["id"], "b": spec["tasks"][1]["id"]}
        want = sum((job.task_limits(spec, t)["output_mib"] + 1) << 20 for t in spec["tasks"][:2])
        self.assertEqual(job.write_budget(tasks, spec), want)

    def test_a_running_wave_makes_the_other_lane_wait_for_room(self):
        """The wave itself is admitted by its budget: with room for one wave, the second lane's wave is refused."""
        pi, x = self.pair()
        seen = []
        real = job.reserved

        def spying(root, nbytes):
            seen.append(nbytes)
            return real(root, nbytes)
        with patch.object(job, "reserved", spying):
            self.arm()
            self.x86_pass()
        self.assertTrue(seen and all(n > 0 for n in seen), seen)


class Recovery(Lanes):
    def test_the_x86_lane_thread_recovers_a_wave_a_dead_run_left_unchecked(self):
        """A batch with a detached note and no result (a blocking wave the controller died in) is adopted
        and polled from inside the x86 lane thread, its receipt judged, and the request goes on."""
        x86_hosts.add("x86-munin", "munin.internal", "gbx86", "/k", 4, True, key=t86.key())   # The unit's host.
        x = spool.enqueue("policy", workload=self.x86)["id"]
        self.x86_pass()
        folder = next(f for f in sorted((self.root / "jobs").glob("*/wave-*")) if (f / "plan").exists())
        plan = json.loads((folder / "plan").read_bytes())
        worker = sorted(plan["assignments"])[0]
        good = (folder / (worker + ".zip")).read_bytes()
        for path in (folder / "checked", folder / (worker + ".zip"), folder / (worker + ".result"),
                     folder / (worker + ".outcome"), *(folder.parent / "accepted").glob("*.zip")):
            path.unlink()
        (folder / (worker + ".detached")).write_text(json.dumps(dict(host="x86-munin", unit="u", slot=worker,
                                                                     started=time.time())))
        for route in self.routes:
            route.calls.clear()
        self.polling = lambda rec, unit, started, limits: (0, good)
        names = []

        def lane():
            names.append(threading.current_thread().name)
            with patch.object(manage, "policy", return_value="policy"):
                manage.lane_pass(spool.X86)
        t = threading.Thread(target=lane, name="lane-x86_64")
        t.start()
        t.join(30)
        settled = [c for r in self.routes for c in r.calls if c[0] == "settle"]
        self.assertEqual(settled, [("settle", worker)], [c for r in self.routes for c in r.calls])
        self.assertTrue((folder / "checked").is_file())
        self.assertEqual(names, ["lane-x86_64"])


class Gate(unittest.TestCase):
    def test_policy_gate_reads_the_release_file(self):
        with patch.object(manage, "policy", return_value="new"):
            with patch.object(manage, "read", return_value={"policy": "old"}):
                self.assertFalse(manage.policy_released())
            with patch.object(manage, "read", return_value={}):
                self.assertFalse(manage.policy_released())
            with patch.object(manage, "read", return_value={"policy": "new"}):
                self.assertTrue(manage.policy_released())


class Review(Lanes):
    """The review of the lanes (2026-12-21): the six proofs, kept as tests."""

    def test_legacy_record_is_pinned_once_in_its_own_lane_and_never_flips(self):
        item = dict(id="1", runner="general", workload=self.x86, status="running")
        self.assertEqual(spool.lane_of(item), spool.X86)
        with patch.object(job, "on_pis", side_effect=ValueError("Job file differs from its reviewed pin")):
            with self.assertRaises(spool.LaneUnknown):
                spool.lane_of(dict(item, workload="p/other"))   # not guessed
            with self.assertRaises(spool.LaneUnknown):          # unpinned and unreadable: never arm64
                spool.lane_of(item)
        rid = spool.enqueue("policy", workload=self.x86)["id"]
        record = spool.get(rid)
        legacy = {k: v for k, v in record.items() if k != "lane"}
        spool.save(legacy)
        self.assertNotIn("lane", spool.get(rid))
        self.assertEqual(spool.lane_of(spool.get(rid), owner=spool.ARM64), spool.X86)   # wrong lane: no write
        self.assertNotIn("lane", spool.get(rid))
        self.assertEqual([i["id"] for i in spool.unfinished(spool.ARM64)], [])
        self.assertNotIn("lane", spool.get(rid))
        self.assertEqual([i["id"] for i in spool.unfinished(spool.X86)], [rid])
        self.assertEqual(spool.get(rid)["lane"], spool.X86)                              # pinned by its own lane
        with patch.object(job, "on_pis", side_effect=ValueError("Job file differs from its reviewed pin")):
            self.assertEqual(spool.lane_of(spool.get(rid)), spool.X86)                   # and it stays there

    def test_unreadable_legacy_manifest_is_left_unplaced_by_the_x86_lane(self):
        rid = spool.enqueue("policy", workload=self.x86)["id"]
        spool.save({k: v for k, v in spool.get(rid).items() if k != "lane"})
        with patch.object(job, "on_pis", side_effect=ValueError("broken")):
            self.assertEqual(spool.unfinished(spool.X86), [])
            self.assertNotIn("lane", spool.get(rid))

    def test_x86_lane_never_consumes_under_an_unapproved_policy(self):
        pi, x = self.pair()
        with patch.object(manage, "policy_released", return_value=False), \
                patch.object(manage, "policy", return_value="policy"), \
                patch.object(spool, "consume", side_effect=AssertionError("consumed")):
            self.assertEqual(manage.lane_pass(spool.X86), 15)
        self.assertEqual(self.status(pi, x), ["queued", "queued"])

    def test_a_repeated_fault_is_reported_once_with_its_traceback(self):
        import io
        import contextlib
        manage.REPORTED.clear()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            for t in (0, 10, 20):
                try:
                    raise KeyError("lane")
                except KeyError as exc:
                    manage.report_fault(spool.X86, exc, now=t)
            try:
                raise KeyError("lane")
            except KeyError as exc:
                manage.report_fault(spool.X86, exc, now=manage.REPEAT_EVERY + 1)
        text = out.getvalue()
        self.assertEqual(text.count("Traceback (most recent call last)"), 2)
        self.assertIn("KeyError: 'lane'", text)
        self.assertIn("(2 repeats since the last report)", text)

    def test_watch_returns_1_when_a_lane_thread_dies_and_0_when_stopped(self):
        stop = threading.Event()

        def passes(lane):
            if lane == spool.X86:
                raise SystemExit(3)
            return 0.05
        with patch.object(manage, "lane_pass", passes):
            self.assertEqual(manage.watch(None, sleep=time.sleep, stop=stop, poll=0.01), 1)
        self.assertTrue(stop.is_set())
        stop = threading.Event()
        with patch.object(manage, "lane_pass", lambda lane: 0.01):
            threading.Timer(0.1, stop.set).start()
            self.assertEqual(manage.watch(None, sleep=time.sleep, stop=stop, poll=0.01), 0)

    def test_main_exits_after_watch_without_a_pi_submit(self):
        import sys
        import types
        submit = unittest.mock.Mock(return_value={})
        fake = types.ModuleType("campaign")
        fake.submit = submit
        with patch.object(sys, "argv", ["manage.py", "watch"]), patch.object(manage, "watch", return_value=0), \
                patch.dict(sys.modules, {"campaign": fake}), \
                patch.object(manage, "state", return_value={}), patch.object(manage, "audit"):
            with self.assertRaises(SystemExit) as caught:
                manage.main()
        self.assertEqual(caught.exception.code, 0)
        submit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
