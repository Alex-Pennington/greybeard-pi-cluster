"""Offline tests: memory bookings on the x86 hosts (x86_book.py, x86_general.Route, x86-book-gate).

A booking is a promise of memory from the controller's admission. These tests pin that it counts like
a running task's declared peak (parity with Route.free and Route.audit), that it is refused when it
does not fit beside bookings and running tasks, that it expires, releases and survives a restart,
that it races a wave without double-claiming memory, and that the forced SSH command refuses
anything but its four commands.
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import general_job as job  # noqa: E402
import test_x86 as t86  # noqa: E402
import test_x86_bundle as base  # noqa: E402
import x86  # noqa: E402
import x86_book  # noqa: E402
import x86_general  # noqa: E402
import x86_hosts  # noqa: E402
from test_general_job import NAME  # noqa: E402

AVAILABLE_KIB = 20 << 20          # 20480 MiB free, less the 4096 MiB floor: 16384 MiB to give.
LIMIT = 16384


def snapshot(name="x86-munin", **changes):
    row = dict(boot="b", now=time.time(), available=AVAILABLE_KIB, kib=32 << 20, cpus=8,
               scratch_kib=100 << 20, scratch_total_kib=200 << 20)
    row.update(changes)
    x86.atomic(x86.base() / "snapshots" / (name + ".json"), json.dumps(row))
    return row


class Pool(unittest.TestCase):
    """A scratch pool with Munin (24576 MiB budget, 6 tasks) and the controller host Saga."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.pool = Path(folder.name)
        patcher = patch.object(x86_hosts, "POOL", self.pool)
        patcher.start()
        self.addCleanup(patcher.stop)
        x86_hosts.add("x86-munin", "munin.internal", "op", "/k", 4, True, key=t86.key())
        x86_hosts.update("x86-munin", mem_budget=24576, max_tasks=6)
        x86_hosts.add("x86-saga", "saga.internal", "op", "/k", 4, True, key=t86.key())
        x86_hosts.update("x86-saga", mem_budget=6144, max_tasks=2, controller=True)
        x86_hosts.add("x86-off", "off.internal", "op", "/k", 4, False, key=t86.key())
        snapshot()
        snapshot("x86-saga")
        snapshot("x86-off")

    def book(self, mib=1000, seconds=600, owner="ymir-test", host="x86-munin", **kw):
        return x86_book.book(host, mib, seconds, owner, **kw)


class Booking(Pool):
    def test_a_booking_is_recorded_and_returned(self):
        out = self.book(4096, 3600, "tyr-pi-cluster-saga")
        self.assertRegex(out["id"], r"bk-[0-9a-f]{16}")
        self.assertEqual((out["host"], out["mib"], out["owner"], out["seconds"], out["memory_max"]),
                         ("x86-munin", 4096, "tyr-pi-cluster-saga", 3600, "4096M"))
        self.assertAlmostEqual(out["expires"] - out["created"], 3600)
        path = self.pool / "x86" / "bookings" / (out["id"] + ".json")
        self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")
        listed = x86_book.listing()
        self.assertEqual([b["id"] for b in listed["bookings"]], [out["id"]])
        self.assertEqual(listed["hosts"]["x86-munin"], dict(booked_mib=4096, count=1, owners=["tyr-pi-cluster-saga"]))
        self.assertEqual(x86_book.booked("x86-munin"), 4096)
        self.assertEqual(x86_book.booked("x86-saga"), 0)

    def test_the_limit_is_what_a_wave_may_use_less_bookings(self):
        self.book(LIMIT, 60)                                     # Exactly everything: fits.
        with self.assertRaises(ValueError) as error:
            self.book(1, 60)
        self.assertIn("Does not fit", str(error.exception))
        self.assertIn("0 MiB to give", str(error.exception))

    def test_one_mib_over_the_limit_is_refused_and_leaves_nothing(self):
        with self.assertRaises(ValueError) as error:
            self.book(LIMIT + 1)
        self.assertIn("Does not fit", str(error.exception))
        self.assertEqual(x86_book.load()[0], [])

    def test_a_booking_counts_against_the_next_one(self):
        self.book(10000)
        self.book(6384)                                          # 16384 in all.
        with self.assertRaises(ValueError):
            self.book(1)

    def test_the_budget_caps_it_below_the_live_free_memory(self):
        x86_hosts.update("x86-munin", mem_budget=8192)
        self.book(8192)
        with self.assertRaises(ValueError):
            self.book(1)

    def test_live_free_memory_caps_it_below_the_budget(self):
        snapshot(available=(4096 + 1000) << 10)                  # 1000 MiB over the floor.
        self.book(1000)
        with self.assertRaises(ValueError):
            self.book(1)

    def test_running_tasks_count_but_a_dead_wave_does_not(self):
        reserved = x86_book.reserved_folder()
        reserved.mkdir(parents=True)
        pid = os.getpid()
        note = dict(host="x86-munin", mib=12000, pid=pid, started=x86_book.started(pid))
        (reserved / ("x86-munin.%d.json" % pid)).write_text(json.dumps(note))
        self.book(4384)
        with self.assertRaises(ValueError) as error:
            self.book(1)
        self.assertIn("12000 MiB reserved by running tasks", str(error.exception))
        x86_book.unreserve()
        gone = dict(note, pid=999999, started=1)                 # A crashed wave: no such process.
        (reserved / "x86-munin.999999.json").write_text(json.dumps(gone))
        (reserved / "x86-munin.77.json").write_text("not json")
        self.assertEqual(x86_book.reservations("x86-munin"), 0)
        self.assertEqual(x86_book.started(os.getpid()), note["started"])
        # Same pid, other start time: a reused pid is not the wave.
        (reserved / ("x86-munin.%d.json" % pid)).write_text(json.dumps(dict(note, started=note["started"] + 1)))
        self.assertEqual(x86_book.reservations("x86-munin"), 0)

    def test_bad_arguments_are_refused(self):
        bad = dict(
            mib=(0, -5, True, 1.5, "100", None, (1 << 20) + 1),
            seconds=(0, -1, True, 2.5, "60", None, x86_book.MAX_SECONDS + 1),
            owner=("", "Tyr", "a b", "a;b", "a\n", "-a", "a-", "x" * 65, "$(id)", "../a", "a/b", "é", None, 5),
            host=("", "munin", "x86-nosuch", "x86-off", "x86-munin\n", "x86-MUNIN", None))
        good = dict(host="x86-munin", mib=100, seconds=60, owner="ymir-test")
        for field, values in bad.items():
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    x86_book.book(**dict(good, **{field: value}))
        self.assertEqual(x86_book.load()[0], [])
        x86_book.book(**dict(good, seconds=x86_book.MAX_SECONDS))        # The cap itself is allowed.
        x86_book.book(**dict(good, owner="a"))
        x86_book.book(**dict(good, owner="a" * 64))

    def test_the_controller_host_needs_the_flag(self):
        with self.assertRaises(ValueError) as error:
            self.book(100, host="x86-saga")
        self.assertIn("--allow-controller", str(error.exception))
        self.assertEqual(self.book(100, host="x86-saga", allow_controller=True)["host"], "x86-saga")
        with self.assertRaises(ValueError):                      # Its own explicit budget still caps it.
            self.book(6144, host="x86-saga", allow_controller=True)
        self.assertEqual(self.book(5944, host="x86-saga", allow_controller=True)["mib"], 5944)

    def test_a_host_with_no_fresh_probe_is_refused(self):
        for changes in (dict(now=time.time() - x86.FRESH_SECONDS - 5), dict(now=time.time() + 600),
                        dict(boot=""), dict(now=None), dict(now="x")):
            with self.subTest(changes=changes):
                snapshot(**changes)
                with self.assertRaises(ValueError) as error:
                    self.book(100)
                self.assertIn("no fresh probe", str(error.exception))
        (self.pool / "x86" / "snapshots" / "x86-munin.json").unlink()
        with self.assertRaises(ValueError):
            self.book(100)
        snapshot(available="many")
        with self.assertRaises(ValueError) as error:
            self.book(100)
        self.assertIn("no usable probe", str(error.exception))

    def test_a_host_without_a_budget_is_refused(self):
        x86_hosts.update("x86-saga", mem_budget="auto")          # A controller host derives none.
        with self.assertRaises(ValueError) as error:
            self.book(100, host="x86-saga", allow_controller=True)
        self.assertIn("no memory budget", str(error.exception))

    def test_the_booking_count_is_bounded(self):
        for _ in range(x86_book.MAX_BOOKINGS):
            self.book(1)
        with self.assertRaises(ValueError) as error:
            self.book(1)
        self.assertIn("Too many", str(error.exception))


class Renewal(Pool):
    def test_reset_on_full_held_host_without_probe(self):
        old = self.book(LIMIT)
        with contextlib.redirect_stderr(io.StringIO()):
            x86.hold(dict(name=old["host"]), "unit", self.pool)
        (x86.base() / "snapshots" / (old["host"] + ".json")).unlink()
        for offset, seconds in enumerate((x86_book.MAX_SECONDS, 1), 10):
            now = old["created"] + offset
            with patch.object(time, "time", return_value=now):
                new = x86_book.renew(old["id"], old["owner"], seconds)
                self.assertEqual(new, dict(old, seconds=seconds, expires=now + seconds))
                self.assertEqual(x86_book.load(), ([{k: new[k] for k in x86_book.FIELDS}], []))

    def test_release_or_expiry_while_waiting_for_lock(self):
        lock = x86_book.locked
        for release in (True, False):
            old = self.book()
            clock = [old["created"]]

            @contextlib.contextmanager
            def delayed():
                if release:
                    with patch.object(x86_book, "locked", lock):
                        x86_book.release(old["id"])
                else:
                    clock[0] = old["expires"]
                with lock():
                    yield

            with patch.object(time, "time", side_effect=lambda: clock[0]), patch.object(x86_book, "locked", delayed):
                with self.assertRaises(x86_book.NoLiveBooking):
                    x86_book.renew(old["id"], old["owner"], 3600)
                self.assertEqual(x86_book.load()[0], [])

    def test_gate_exit_codes_and_output_in_scratch_pool(self):
        # Run the actual execve chain with only the controller directory redirected.
        gate = self.pool / "x86-book-gate"
        gate.write_bytes((HERE / gate.name).read_bytes())
        (self.pool / "x86_book.py").write_text(
            "import runpy, sys, pathlib; sys.path.insert(0, %r); import x86_hosts; "
            "x86_hosts.POOL = pathlib.Path(%r); runpy.run_module('x86_book', run_name='__main__')"
            % (str(HERE), str(self.pool)))
        old = self.book()

        def run(booking=old["id"], owner=old["owner"], seconds=60):
            command = f"renew {booking} --owner {owner} --seconds {seconds}"
            return subprocess.run([sys.executable, "-B", str(gate)], capture_output=True, text=True,
                                  env={"SSH_ORIGINAL_COMMAND": command})

        done = run()
        self.assertEqual(done.returncode, 0, done.stderr)
        new = json.loads(done.stdout)
        self.assertEqual(new, dict(old, seconds=60, expires=new["expires"]))
        self.assertEqual(new["expires"], x86_book.load()[0][0]["expires"])
        self.assertEqual(run(seconds=x86_book.MAX_SECONDS + 1).returncode, 2)
        wrong = run(owner="other")
        self.assertEqual(wrong.returncode, 3)
        self.assertEqual(wrong.stdout, "")
        self.assertEqual(wrong.stderr, "No matching live booking\n")
        x86_book.release(old["id"])
        gone = run()
        self.assertEqual((gone.returncode, gone.stderr), (3, wrong.stderr))


class Lifetime(Pool):
    def test_a_booking_expires_on_its_own(self):
        t0 = time.time()
        out = x86_book.book("x86-munin", LIMIT, 100, "ymir-test", now=t0)
        self.assertEqual(x86_book.booked("x86-munin", t0 + 99.9), LIMIT)
        self.assertEqual(x86_book.booked("x86-munin", t0 + 100), 0)          # Expired exactly at expires.
        self.assertEqual(x86_book.listing(t0 + 100)["bookings"], [])
        self.assertEqual(x86_book.listing(t0 + 50)["bookings"][0]["remaining"], 50)
        with self.assertRaises(ValueError):                                  # Still full just before.
            x86_book.book("x86-munin", 1, 10, "ymir-test", now=t0 + 99)
        again = x86_book.book("x86-munin", LIMIT, 100, "ymir-test", now=t0 + 100)   # Room again; the old file is pruned.
        self.assertEqual([p.stem for p in (self.pool / "x86" / "bookings").glob("bk-*.json")], [again["id"]])
        self.assertNotEqual(again["id"], out["id"])

    def test_release_frees_the_memory(self):
        out = self.book(LIMIT)
        with self.assertRaises(ValueError):
            self.book(1)
        self.assertEqual(x86_book.release(out["id"])["mib"], LIMIT)
        self.assertEqual(x86_book.booked("x86-munin"), 0)
        self.book(LIMIT)
        with self.assertRaises(ValueError) as error:
            x86_book.release(out["id"])                                      # Already released.
        self.assertIn("No such booking", str(error.exception))

    def test_release_by_another_owner_is_refused(self):
        out = self.book(100, owner="ymir-a")
        with self.assertRaises(ValueError):
            x86_book.release(out["id"], owner="ymir-b")
        self.assertEqual(x86_book.booked("x86-munin"), 100)
        x86_book.release(out["id"], owner="ymir-a")
        for bad in ("", "bk-1", "../x", "bk-" + "0" * 16 + "/", None, "BK-" + "0" * 16):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                x86_book.release(bad)

    def test_an_expired_booking_cannot_be_released_and_does_not_block(self):
        t0 = time.time()
        out = x86_book.book("x86-munin", 100, 10, "ymir-test", now=t0)
        with self.assertRaises(ValueError):
            x86_book.release(out["id"], now=t0 + 11)

    def test_bookings_survive_a_restart(self):
        out = self.book(5000, 3600, "tyr-pi-cluster-saga")
        code = ("import sys, json; from pathlib import Path; sys.path.insert(0, %r); import x86_hosts; "
                "x86_hosts.POOL = Path(%r); import x86_book; "
                "print(json.dumps(x86_book.listing()['bookings']))" % (str(HERE), str(self.pool)))
        run = subprocess.run([sys.executable, "-I", "-B", "-c", code], capture_output=True, text=True, check=True)
        listed = json.loads(run.stdout)
        self.assertEqual([(b["id"], b["mib"], b["owner"]) for b in listed], [(out["id"], 5000, "tyr-pi-cluster-saga")])
        importlib.reload(x86_book)                                           # A restarted manager: no memory kept.
        self.assertEqual(x86_book.booked("x86-munin"), 5000)

    def test_unreadable_files_count_for_nothing_and_are_named(self):
        out = self.book(100)
        folder = self.pool / "x86" / "bookings"
        (folder / ("bk-" + "a" * 16 + ".json")).write_text("{")
        (folder / ("bk-" + "b" * 16 + ".json")).write_text(json.dumps(dict(id="bk-" + "c" * 16)))
        listed = x86_book.listing()
        self.assertEqual([b["id"] for b in listed["bookings"]], [out["id"]])
        self.assertEqual(len(listed["unreadable"]), 2)

    def test_status_gains_booking_keys_and_keeps_the_rest(self):
        self.book(300)
        self.book(200, owner="ymir-b")
        report = dict(hosts={"x86-munin": dict(state="ready"), "x86-saga": dict(state="ready")}, ready=1)
        out = x86_book.annotate(report)
        self.assertEqual((out["booked_mib"], out["bookings"], out["ready"]), (500, 2, 1))
        self.assertEqual((out["hosts"]["x86-munin"]["booked_mib"], out["hosts"]["x86-munin"]["bookings"],
                          out["hosts"]["x86-munin"]["state"]), (500, 2, "ready"))
        self.assertEqual(out["hosts"]["x86-saga"]["booked_mib"], 0)

    def test_status_shows_the_scratch_kills_the_probe_read(self):
        snapshots = self.pool / "x86" / "snapshots"
        snapshots.mkdir(parents=True, exist_ok=True)
        kills = dict(readable=True, entries=[dict(unit="u", utc=1.0, message="exceeded scratch_mib (9 bytes used)")])
        (snapshots / "x86-munin.json").write_text(json.dumps(dict(scratch_kills=kills)))
        report = dict(hosts={"x86-munin": dict(state="ready"), "x86-saga": dict(state="ready")}, ready=1)
        out = x86_book.annotate(report)
        self.assertEqual(out["hosts"]["x86-munin"]["scratch_kills"], kills)
        self.assertIsNone(out["hosts"]["x86-saga"]["scratch_kills"])

    def test_the_command_line(self):
        def run(*args):
            code = ("import sys; from pathlib import Path; sys.path.insert(0, %r); import x86_hosts; "
                    "x86_hosts.POOL = Path(%r); import x86_book; x86_book.main(sys.argv[1:])"
                    % (str(HERE), str(self.pool)))
            return subprocess.run([sys.executable, "-I", "-B", "-c", code, *args], capture_output=True, text=True)
        done = run("book", "x86-munin", "--mib", "100", "--seconds", "60", "--owner", "ymir-cli")
        self.assertEqual(done.returncode, 0, done.stderr)
        got = json.loads(done.stdout)
        self.assertEqual(json.loads(run("bookings").stdout)["bookings"][0]["id"], got["id"])
        refused = run("book", "x86-munin", "--mib", str(LIMIT), "--seconds", "60", "--owner", "ymir-cli")
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(refused.stdout, "")
        self.assertIn("Does not fit", refused.stderr)
        self.assertNotEqual(run("book", "x86-munin", "--mib", "1", "--seconds", "60", "--owner", "Bad Owner").returncode, 0)
        for booking, owner, seconds in (("bad", "a", "1"), (got["id"], "A", "1"),
                                        (got["id"], "a", "0"), (got["id"], "a", "-1"),
                                        (got["id"], "a", "1.5")):
            self.assertEqual(run("renew", booking, "--owner", owner, "--seconds", seconds).returncode, 2)
        self.assertEqual(run("release", got["id"], "--owner", "ymir-cli").returncode, 0)
        self.assertEqual(json.loads(run("bookings").stdout)["bookings"], [])


class Wave(base.X86Staged):
    """The general runner's admission with bookings: parity with a running task's declared peak."""

    def setUp(self):
        super().setUp()
        x86_hosts.add("x86-munin", "munin.internal", "gbx86", "/k", 4, True, key=t86.key())
        x86_hosts.update("x86-munin", mem_budget=24576, max_tasks=6)
        self.rec = x86_hosts.records()[0]
        self.route = x86_general.Route(NAME, job.approved(NAME)[0], run=lambda *a, **k: (0, b""),
                                       probe=self.probe, wait=0)
        x86.atomic(x86.base() / "managed" / "x86-munin.json", json.dumps(dict(bundles=[self.route.digest])))
        self.available = AVAILABLE_KIB
        self.route.limits = {f"t{i}": dict(peak_ram_mib=8000, scratch_mib=0, output_mib=0) for i in range(6)}
        self.addCleanup(self.route.close)
        snapshot()

    def probe(self, rec):
        return dict(boot="b", now=time.time(), available=self.available, kib=32 << 20, cpus=8,
                    scratch_kib=100 << 20, scratch_total_kib=200 << 20)

    def audit(self, count, route=None):
        route = route or self.route
        workers = [f"x86-munin.{i}" for i in range(count)]
        tasks = {w: f"t{i}" for i, w in enumerate(workers)}
        member = ("ready", self.rec, dict(boot="b"), {})
        with patch.object(x86, "state", return_value={"x86-munin": member}), \
                patch.object(x86, "checks", return_value={}):
            return route.audit(workers, tasks)[1]

    def book(self, mib, **kw):
        snapshot(**kw)
        return x86_book.book("x86-munin", mib, 3600, "ymir-test")

    def test_without_bookings_two_8000_tasks_fit_and_three_do_not(self):
        self.assertEqual(self.audit(2), {"x86-munin.0", "x86-munin.1"})
        self.route.close()
        self.assertEqual(self.audit(3), set())

    def test_a_booking_blocks_a_task_that_would_not_fit(self):
        self.book(385)                                           # 16384 less 385 is 15999: two 8000 do not fit.
        self.assertEqual(self.audit(2), set())
        self.route.close()                                       # The x86 lock is held until the wave ends.
        self.assertEqual(self.audit(1), {"x86-munin.0"})
        self.assertEqual(self.route.free(self.rec, self.probe(self.rec))[2], LIMIT - 385)

    def test_a_booking_that_leaves_room_blocks_nothing(self):
        self.book(384)                                           # Exactly 16000 left: two 8000 fit.
        self.assertEqual(self.audit(2), {"x86-munin.0", "x86-munin.1"})

    def test_planning_sees_bookings_too(self):
        self.book(5000)
        row = self.probe(self.rec)
        with patch.object(x86, "state", return_value={"x86-munin": ("ready", self.rec, row, {})}):
            self.route.ready()
            self.assertEqual(self.route.info["x86-munin"]["free"], LIMIT - 5000)
            self.assertTrue(self.route.admit("x86-munin.0", "t0", {}))
            self.assertFalse(self.route.admit("x86-munin.1", "t1", {"x86-munin.0": "t0"}))   # 16000 > 11384.
        x86_book.release(x86_book.load()[0][0]["id"])
        with patch.object(x86, "state", return_value={"x86-munin": ("ready", self.rec, row, {})}):
            self.route.ready()
            self.assertTrue(self.route.admit("x86-munin.1", "t1", {"x86-munin.0": "t0"}))

    def test_free_never_goes_below_zero(self):
        self.book(LIMIT)
        self.available = 5 << 20                                 # The host's memory fell under its bookings.
        self.assertEqual(self.route.free(self.rec, self.probe(self.rec))[2], 0)

    def test_running_tasks_are_never_displaced_by_a_booking(self):
        self.assertEqual(self.audit(2), {"x86-munin.0", "x86-munin.1"})          # 16000 MiB running, held open.
        self.assertEqual(x86_book.reservations("x86-munin"), 16000)
        with self.assertRaises(ValueError) as error:
            x86_book.book("x86-munin", 385, 60, "ymir-test")
        self.assertIn("16000 MiB reserved by running tasks", str(error.exception))
        self.assertEqual(x86_book.book("x86-munin", 384, 60, "ymir-test")["mib"], 384)
        self.assertEqual(x86_book.reservations("x86-munin"), 16000)             # The wave's claim is untouched.
        self.route.close()                                                       # The wave ends: room again.
        self.assertEqual(x86_book.reservations("x86-munin"), 0)
        self.assertEqual(x86_book.book("x86-munin", 8000, 60, "ymir-test")["mib"], 8000)

    def test_a_host_the_wave_does_not_admit_keeps_no_reservation(self):
        self.assertEqual(self.audit(2), {"x86-munin.0", "x86-munin.1"})
        self.assertEqual(x86_book.reservations("x86-munin"), 16000)
        self.route.close()
        self.book(385)
        self.assertEqual(self.audit(2), set())                   # The booking now blocks the same wave.
        self.assertEqual(x86_book.reservations("x86-munin"), 0)
        # A route that audits twice without closing: the second audit's refusal drops its first claim.
        self.route.close()
        self.route.limits["t1"] = dict(peak_ram_mib=8000, scratch_mib=0, output_mib=0)
        x86_book.release(x86_book.load()[0][0]["id"])
        self.assertEqual(self.audit(2), {"x86-munin.0", "x86-munin.1"})
        self.assertEqual(x86_book.reservations("x86-munin"), 16000)
        x86_book.unreserve("x86-munin")
        self.assertEqual(x86_book.reservations("x86-munin"), 0)

    def test_the_booking_module_is_pinned(self):
        self.assertIn("x86_book.py", x86_general.PIN_FILES)
        self.assertNotIn("x86_book.py", x86_general.WORKER_FILES)
        self.assertNotIn("x86_book.py", x86.ROLE)

    def test_a_booking_racing_a_wave_never_double_claims(self):
        """Two 8000 MiB tasks (16000) against a 4000 MiB booking on 16384: both cannot hold. Whichever
        takes the booking lock second sees the first, over many races."""
        outcomes = set()
        member = ("ready", self.rec, dict(boot="b"), {})
        for round_ in range(40):
            for path in (x86.base() / "bookings").glob("bk-*.json"):
                path.unlink()
            self.route.close()
            route = x86_general.Route(NAME, job.approved(NAME)[0], run=lambda *a, **k: (0, b""),
                                      probe=self.probe, wait=0)
            route.limits = self.route.limits
            gate, result = threading.Barrier(2), {}

            def wave():
                gate.wait()
                result["wave"] = len(route.audit(["x86-munin.0", "x86-munin.1"], {"x86-munin.0": "t0", "x86-munin.1": "t1"})[1]) == 2

            def booking():
                gate.wait()
                try:
                    x86_book.book("x86-munin", 4000, 60, "ymir-test")
                    result["booking"] = True
                except ValueError:
                    result["booking"] = False
            with patch.object(x86, "state", return_value={"x86-munin": member}), \
                    patch.object(x86, "checks", return_value={}):
                threads = [threading.Thread(target=wave), threading.Thread(target=booking)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
            route.close()
            self.assertEqual(sorted(result), ["booking", "wave"])
            self.assertNotEqual(result["wave"], result["booking"], (round_, result))   # Exactly one wins.
            outcomes.add((result["wave"], result["booking"]))
        self.assertTrue(outcomes <= {(True, False), (False, True)})

    def test_many_bookings_at_once_never_oversell(self):
        snapshot()
        done, errors = [], []
        gate = threading.Barrier(12)

        def go(index):
            gate.wait()
            try:
                done.append(x86_book.book("x86-munin", 3000, 60, "ymir-%d" % index)["id"])
            except ValueError as error:
                errors.append(str(error))
        threads = [threading.Thread(target=go, args=(i,)) for i in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(done), 5)                           # 5 x 3000 = 15000; a sixth would be 18000 > 16384.
        self.assertEqual(len(errors), 7)
        self.assertEqual(x86_book.booked("x86-munin"), 15000)

    def test_a_busy_lock_waits_then_refuses(self):
        ticks = iter(range(0, 100))
        with x86_book.locked():
            with self.assertRaises(ValueError) as error:
                with x86_book.locked(wait=3, sleep=lambda s: None, clock=lambda: next(ticks)):
                    pass
        self.assertIn("busy", str(error.exception))


def load_gate():
    loader = importlib.machinery.SourceFileLoader("x86_book_gate", str(HERE / "x86-book-gate"))
    spec = importlib.util.spec_from_loader("x86_book_gate", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class ForcedCommand(unittest.TestCase):
    """provision/x86-book-gate: SSH_ORIGINAL_COMMAND in, a fixed x86_book.py argument list out."""

    def setUp(self):
        self.gate = load_gate()
        quiet = patch.object(sys, "stderr", io.StringIO())      # The gate's refusals go to the caller's stderr.
        quiet.start()
        self.addCleanup(quiet.stop)

    BOOK = "book --host x86-munin --mib 4096 --seconds 3600 --owner tyr-pi-cluster-saga"

    def test_the_four_commands_parse_to_fixed_argument_lists(self):
        self.assertEqual(self.gate.parse(self.BOOK),
                         ["book", "x86-munin", "--mib", "4096", "--seconds", "3600", "--owner", "tyr-pi-cluster-saga"])
        command = "renew bk-0123456789abcdef --owner ymir-a --seconds 60"
        self.assertEqual(self.gate.parse(command), command.split())
        for bad in (command + " extra", command + ";id", command + "\n", command.replace("60", "060"),
                    command.replace("ymir-a", "A"), command.replace("bk-", "../"), command.replace(" ", "  ")):
            with self.subTest(command=bad), self.assertRaises(ValueError):
                self.gate.parse(bad)
        self.assertEqual(self.gate.parse("release bk-0123456789abcdef --owner ymir-a"),
                         ["release", "bk-0123456789abcdef", "--owner", "ymir-a"])
        self.assertEqual(self.gate.parse("bookings"), ["bookings"])

    def test_injection_and_anything_else_is_refused(self):
        evil = [
            self.BOOK + "; id", self.BOOK + " && id", self.BOOK + " | cat", self.BOOK + " $(id)", self.BOOK + " `id`",
            self.BOOK + "\n", self.BOOK + "\nid", "\n" + self.BOOK, " " + self.BOOK, self.BOOK + " ", self.BOOK + "\t",
            self.BOOK.replace("tyr-pi-cluster-saga", "a;id"), self.BOOK.replace("tyr-pi-cluster-saga", "$(id)"),
            self.BOOK.replace("tyr-pi-cluster-saga", "a b"), self.BOOK.replace("tyr-pi-cluster-saga", "../a"),
            self.BOOK.replace("tyr-pi-cluster-saga", "Tyr"), self.BOOK.replace("tyr-pi-cluster-saga", "a\nb"),
            self.BOOK.replace("x86-munin", "x86-munin;id"), self.BOOK.replace("x86-munin", "munin"),
            self.BOOK.replace("x86-munin", "x86-MUNIN"), self.BOOK.replace("4096", "04096"),
            self.BOOK.replace("4096", "0"), self.BOOK.replace("4096", "-1"), self.BOOK.replace("4096", "4096.5"),
            self.BOOK.replace("4096", "\uff14\uff10"), self.BOOK.replace("4096", "1" * 10),
            self.BOOK.replace("3600", "1e3"), self.BOOK.replace("3600", "0x10"),
            self.BOOK.replace("book ", "book  "), self.BOOK + " --allow-controller",
            self.BOOK + " --owner other", self.BOOK.replace("--mib 4096 --seconds 3600", "--seconds 3600 --mib 4096"),
            "BOOK" + self.BOOK[4:], "bookings extra", "bookings; id", "bookings\n", "release bk-0123456789abcdef",
            "release bk-0123456789abcde --owner a", "release bk-0123456789abcdef --owner a;id",
            "release ../x --owner a", "release bk-0123456789ABCDEF --owner a",
            "status", "x86 status", "sh", "bash -c id", "scp -t /tmp", "sftp", "cat /etc/passwd", "", " ", "\x00",
            self.BOOK + "\x00", "rsync --server", "env", "id", "book", "release", "-h", "--help",
        ]
        for command in evil:
            with self.subTest(command=command), self.assertRaises(ValueError):
                self.gate.parse(command)
        for not_text in (None, b"bookings", 5, ["bookings"]):
            with self.subTest(command=not_text), self.assertRaises(ValueError):
                self.gate.parse(not_text)

    def test_only_host_limits_book_for_this_key(self):
        self.assertEqual(self.gate.parse(self.BOOK, ("x86-munin",))[1], "x86-munin")
        self.assertEqual(self.gate.parse(self.BOOK, ("x86-gangleri", "x86-munin"))[1], "x86-munin")
        with self.assertRaises(ValueError):
            self.gate.parse(self.BOOK, ("x86-gangleri",))
        self.assertEqual(self.gate.parse("bookings", ("x86-gangleri",)), ["bookings"])
        self.assertEqual(self.gate.only_hosts([]), ())
        self.assertEqual(self.gate.only_hosts(["--only-host", "x86-a", "--only-host", "x86-b"]), ("x86-a", "x86-b"))
        for bad in (["--only-host"], ["x86-a"], ["--only-host", "x86-a;id"], ["--other", "x"]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.gate.only_hosts(bad)

    def test_main_runs_only_the_booking_module_with_a_clean_environment(self):
        calls = []
        with patch.object(self.gate.os, "execve", side_effect=lambda *a: calls.append(a)):
            self.gate.main([], {"SSH_ORIGINAL_COMMAND": self.BOOK, "LD_PRELOAD": "/x", "PYTHONPATH": "/y"})
        (path, argv, env), = calls
        self.assertEqual(path, "/usr/bin/python3")
        self.assertEqual(argv[:3], ["python3", "-B", str(HERE / "x86_book.py")])
        self.assertEqual(argv[3:], self.gate.parse(self.BOOK))
        self.assertEqual(set(env), {"PATH", "LANG"})

    def test_main_refuses_without_running_anything(self):
        with patch.object(self.gate.os, "execve", side_effect=AssertionError("ran")):
            for environ in ({}, {"SSH_ORIGINAL_COMMAND": "id"}, {"SSH_ORIGINAL_COMMAND": self.BOOK + ";id"},
                            {"SSH_ORIGINAL_COMMAND": ""}):
                with self.subTest(environ=environ):
                    self.assertEqual(self.gate.main([], environ), 2)
            self.assertEqual(self.gate.main(["--junk"], {"SSH_ORIGINAL_COMMAND": self.BOOK}), 2)
            self.assertEqual(self.gate.main(["--only-host", "x86-gangleri"], {"SSH_ORIGINAL_COMMAND": self.BOOK}), 2)

    def test_the_gate_and_the_module_agree_on_names(self):
        self.assertEqual(self.gate.OWNER, "(" + x86_book.OWNER.pattern + ")")
        self.assertEqual(self.gate.HOST, "(" + x86_hosts.NAME.pattern + ")")
        self.assertEqual(self.gate.NUMBER, "([1-9][0-9]{0,8})")
        self.assertTrue(os.access(HERE / "x86-book-gate", os.X_OK))
        self.assertEqual((HERE / "x86-book-gate").read_text().splitlines()[0], "#!/usr/bin/python3 -B")

    def test_what_the_gate_accepts_the_module_takes_end_to_end(self):
        """The gate's own output goes straight to x86_book.main: a refusal there is a non-zero exit."""
        pool = tempfile.TemporaryDirectory()
        self.addCleanup(pool.cleanup)
        with patch.object(x86_hosts, "POOL", Path(pool.name)):
            x86_hosts.add("x86-munin", "munin.internal", "op", "/k", 4, True, key=t86.key())
            x86_hosts.update("x86-munin", mem_budget=24576)
            snapshot()
            args = self.gate.parse(self.BOOK)
            with patch("builtins.print") as shown:
                x86_book.main(args)
            made = json.loads(shown.call_args[0][0])
            self.assertEqual((made["host"], made["mib"]), ("x86-munin", 4096))
            with contextlib.redirect_stdout(io.StringIO()):
                x86_book.main(self.gate.parse("release %s --owner tyr-pi-cluster-saga" % made["id"]))
            self.assertEqual(x86_book.load()[0], [])


if __name__ == "__main__":
    unittest.main()
