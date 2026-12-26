"""Offline tests for board slots: general_slot_worker.py on a board, measured.py on what a task takes, and
general_flow.py giving a board as many tasks as their memory allows. The worker tests run the real worker in child
processes, as test_general_job.WorkerEndToEnd does; the dispatch tests use test_general_flow's fake play."""
import collections
import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import time
import unittest
from unittest.mock import patch
import zipfile

import general_flow as flow
import general_job as job
import general_slot_worker as slots
import general_worker
import manage
import measured
from test_general_flow import Case, FOLDER
from test_general_job import NAME, dump, issue1_shaped

HERE = Path(__file__).resolve().parent
TOKEN = "0" * 32
POINT = dict(flags="throttled=0x0", power=dict(uptime=1000.0), utc=0.0, temp=40000, swap=0, carrier=1)


class Board(unittest.TestCase):
    """One board: a request folder, a /run/user stand-in and this machine's name and boot."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.path = self.tmp / "request"
        self.path.mkdir(mode=0o700)
        self.run_dir = self.tmp / "run"
        (self.run_dir / str(os.getuid())).mkdir(parents=True)
        self.state = self.run_dir / str(os.getuid()) / slots.STATE
        self.name = platform.node()
        self.boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()

    def spec(self, index, cost=40, floor=192, peak=32, exit_codes=(0,), expect=None, bundle=0, stop=None,
             alone=None, **more):
        return dict(name=self.name, boot=self.boot, task="t%d" % index, key=job.key("t%d" % index),
                    argv=["/usr/bin/python3", "-I", "run.py", "../attempt"], exit_codes=list(exit_codes),
                    tolerate_power=False,
                    limits=dict(peak_ram_mib=peak, scratch_mib=2, timeout_seconds=60, output_mib=1,
                                min_available_mib=floor),
                    slot=dict(index=index, cost_mib=cost, bundle_mib=bundle,
                              **{k: v for k, v in dict(expect_mib=expect, stop_mib=stop, alone=alone).items()
                                 if v is not None}),
                    **more)

    @contextlib.contextmanager
    def refused(self, why):
        """The reserve step turns the task away with this reason as its exit status."""
        with self.assertRaises(SystemExit) as out:
            yield
        self.assertEqual(slots.REFUSED.get(out.exception.code), why)

    def note(self, index, cost_mib=40, pid=None, age=0.0, folder=None, **more):
        self.state.mkdir(mode=0o700, exist_ok=True)
        (self.state / ("%d.json" % index)).write_text(json.dumps(dict(
            token=TOKEN, cost_kib=cost_mib * 1024, folder=str(folder or self.path / ("slot-%d" % index)),
            utc=time.time() - age, pid=pid, **more)))


class Reserve(Board):
    """The reserve step. The first task: its floor. One more: what is left after its cost and the neighbours' growth."""
    MORE = slots.RESERVE + slots.OVERHEAD       # what one more task needs beside its cost and what others are owed

    def reserve(self, available_mib, index=0, running=(), held_kib=0, point=None, **spec):
        point = dict(POINT, available=available_mib * 1024, **(point or {}))
        argv = ["reserve", TOKEN, self.name, self.boot, "0" * 64, json.dumps(self.spec(index, **spec))]
        base = slots.base
        with patch.object(base, "RUN", self.run_dir), patch.object(base.platform, "machine", return_value="aarch64"), \
                patch.object(base, "health", return_value=point), patch.object(base, "slot", return_value=self.path), \
                patch.object(base, "power_ok", return_value=True), \
                patch.object(slots.subprocess, "check_output", return_value="tmpfs\n"), \
                patch.object(slots, "running", side_effect=lambda folder, k: k in running), \
                patch.object(slots, "task_rss", return_value=held_kib), \
                patch.object(sys, "argv", ["w"] + argv), patch.object(sys, "stdout", io.StringIO()):
            slots.main()
            return sys.stdout.getvalue().strip()

    def test_an_empty_board_is_judged_by_the_floor_alone(self):
        self.assertEqual(self.reserve(192), str(self.path))
        with self.refused("memory"):
            self.reserve(191)
        note = json.loads((self.state / "0.json").read_bytes())
        self.assertEqual((note["cost_kib"], note["pid"], note["token"]), (40 * 1024, None, TOKEN))

    def edge(self, need, **more):
        """The board takes the task with `need` MiB available and turns it away with one less."""
        self.assertEqual(self.reserve(need, **more), str(self.path))
        (self.state / ("%d.json" % more.get("index", 0))).unlink()
        with self.refused("full"):
            self.reserve(need - 1, **more)

    def test_a_reserved_neighbour_is_owed_its_whole_cost_and_its_worker(self):
        self.note(1, cost_mib=100)
        self.edge(self.MORE + 40 + 100 + slots.OVERHEAD)

    def test_the_floor_is_for_a_board_without_a_task(self):
        self.note(1, cost_mib=10)
        self.assertEqual(self.reserve(400, floor=675), str(self.path))

    def test_a_running_neighbour_is_owed_what_it_has_not_taken_yet(self):
        home = self.path / "slot-1"
        home.mkdir()
        (home / "file").write_bytes(b"x" * (10 << 20))       # 10 MiB of its unpacked bundle and scratch
        self.note(1, cost_mib=100, pid=os.getpid(), folder=home)
        # 100 MiB cost, 30 resident and 10 in files: 60 still owed.
        self.edge(self.MORE + 40 + 60, running={1}, held_kib=30 * 1024)
        # One that holds more than its cost is owed nothing, and gives nothing back.
        self.edge(self.MORE + 40, running={1}, held_kib=500 * 1024)

    def test_a_neighbour_past_its_measured_figure_is_owed_its_declared_cost(self):
        self.note(1, cost_mib=300, expect_kib=100 * 1024, pid=os.getpid(), folder=self.path)
        self.edge(self.MORE + 40 + 10, running={1}, held_kib=90 * 1024)
        self.edge(self.MORE + 40 + 190, running={1}, held_kib=110 * 1024)

    def test_a_neighbours_link_to_the_shared_bundle_is_not_memory_it_has_taken(self):
        home = self.path / "slot-1"
        home.mkdir()
        (self.path / "bundle.zip").write_bytes(b"x" * (8 << 20))
        os.link(self.path / "bundle.zip", home / "bundle.zip")
        (home / "file").write_bytes(b"x" * (10 << 20))
        self.assertEqual(slots.files_kib(home), 10 * 1024)

    def test_a_file_a_neighbour_removes_while_it_is_read_holds_nothing(self):
        home = self.path / "slot-1"
        home.mkdir()
        (home / "file").write_bytes(b"x" * 4096)
        real = os.walk

        def walk(top):
            for root, dirs, files in real(top):
                yield root, dirs, files + ["gone"]
        with patch.object(slots.os, "walk", side_effect=walk):
            self.assertEqual(slots.files_kib(home), 4)
        self.assertEqual(slots.files_kib(self.path / "slot-3"), 0)

    def test_two_reservations_do_not_read_the_board_at_once(self):
        self.state.mkdir(mode=0o700, exist_ok=True)
        done = []
        with (self.state / "reserve.lock").open("a") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            late = threading.Thread(target=lambda: done.append(self.reserve(self.MORE + 40 + 100 + slots.OVERHEAD)))
            late.start()
            time.sleep(.3)
            self.assertEqual(done, [])
            self.assertFalse((self.state / "0.json").exists())
            self.note(1, cost_mib=100)      # The other reservation's note, written before it lets go.
        late.join(30)
        self.assertEqual(done, [str(self.path)])

    def test_every_neighbour_counts(self):
        for index in (1, 2, 3):
            self.note(index, cost_mib=50)
        self.edge(self.MORE + 40 + 3 * (50 + slots.OVERHEAD))

    def test_an_ended_task_and_an_unused_reservation_are_owed_nothing(self):
        self.note(1, cost_mib=100, pid=4242)                                # ran, and its lock is free
        self.note(2, cost_mib=100, age=slots.RESERVE_SECONDS + 1)           # reserved, never started
        self.assertEqual(self.reserve(192), str(self.path))

    def test_only_the_shared_bundle_is_credited_as_cache(self):
        (self.path / "bundle.zip").write_bytes(os.urandom(8 << 20))
        other = self.path / "slot-1"
        other.mkdir()
        (other / "scratch").write_bytes(os.urandom(8 << 20))                # a neighbour's files: not a cache
        self.assertEqual(self.reserve(184), str(self.path))
        with self.refused("memory"):
            self.reserve(183)

    def test_a_measured_figure_takes_the_place_of_the_declared_one(self):
        for index in (1, 2, 3):
            self.note(index, cost_mib=131, expect_kib=67 * 1024)
        self.edge(self.MORE + 67 + 3 * (67 + slots.OVERHEAD), cost=131, peak=128, expect=67)
        self.reserve(900, cost=131, peak=128, expect=67)
        self.assertEqual(json.loads((self.state / "0.json").read_bytes())["expect_kib"], 67 * 1024)

    def test_a_bundle_that_is_not_staged_yet_is_still_to_come(self):
        self.note(1, cost_mib=50)
        need = self.MORE + 40 + 50 + slots.OVERHEAD
        self.edge(need + 40, bundle=40)
        (self.path / "bundle.zip").write_bytes(os.urandom(40 << 20))    # staged: already out of the reading
        self.edge(need, bundle=40)

    def test_a_power_flag_heat_or_a_task_that_must_be_alone_keeps_a_board_at_one_task(self):
        for point in (dict(flags="throttled=0x50000"), dict(flags="throttled=0x80000"), dict(temp=slots.SHARE_TEMP)):
            with self.subTest(point):
                self.assertEqual(self.reserve(900, point=point), str(self.path))     # the first task: as before
                self.note(1, cost_mib=10)
                with self.refused("full"):
                    self.reserve(900, point=point)
                (self.state / "1.json").unlink()
        self.note(1, cost_mib=10)
        with self.refused("full"):
            self.reserve(900, alone=True)
        self.note(1, cost_mib=10, alone=True)
        with self.refused("full"):
            self.reserve(900)

    def test_each_refusal_has_its_reason(self):
        with patch.object(slots.base, "healthy", return_value=False), self.refused("health"):
            self.reserve(600)
        self.note(1)
        with patch.object(slots.base, "healthy", return_value=False), self.refused("full"):
            self.reserve(600)
        with (self.state / "0.lock").open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with self.refused("slot in use"):
                self.reserve(600)
        with (self.run_dir / str(os.getuid()) / "greybeard-batch.lock").open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with self.refused("board in use"):
                self.reserve(600)
        text = (HERE / "general_slots.yml").read_text()
        self.assertIn(str(slots.REFUSED).replace('"', "'"), text)      # the play names the same reasons

    def test_the_slot_is_checked(self):
        for bad in (dict(index=4), dict(index=-1), dict(index=True), dict(cost=33), dict(cost=40.0),
                    dict(expect=41), dict(expect=0), dict(expect=30.0), dict(bundle=-1), dict(bundle=1.5),
                    dict(stop=0), dict(stop=33), dict(stop=8.0)):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "Slot"):
                self.reserve(600, **bad)

    def test_only_reserve_and_run(self):
        argv = ["cleanup", TOKEN, self.name, self.boot, "0" * 64, "{}"]
        with patch.object(slots.base.platform, "machine", return_value="aarch64"), \
                patch.object(sys, "argv", ["w"] + argv), self.assertRaisesRegex(ValueError, "Action"):
            slots.main()


class Run(Board):
    """The real slot worker and the real one-task worker in child processes."""

    SCRIPT = ("import os, pathlib, sys, time\n"
              "pathlib.Path(sys.argv[1], 'cpu').write_text(str(sorted(os.sched_getaffinity(0))))\n"
              "time.sleep(%s)\n")

    def bundle(self, seconds=0):
        with zipfile.ZipFile(self.path / "bundle.zip", "w") as z:
            z.writestr("run.py", self.SCRIPT % seconds)
        return job.digest(self.path / "bundle.zip")

    def worker(self, module, action, spec, digest):
        driver = self.tmp / ("driver-%s.py" % module)
        base = "m.base" if module == "general_slot_worker" else "m"
        driver.write_text(
            "import sys\nfrom pathlib import Path\n"
            f"sys.path.insert(0, {str(HERE)!r})\n"
            f"import {module} as m\n"
            f"g = {base}\n"
            f"g.RUN = Path({str(self.run_dir)!r})\n"
            "g.platform.machine = lambda: 'aarch64'\n"
            "g.health = lambda: dict(flags='throttled=0x0', power=dict(uptime=1000.0), utc=0.0,\n"
            "                        temp=40000, available=600000, swap=0, carrier=1)\n"
            f"g.slot = lambda token, cleanup: Path({str(self.path)!r})\n"
            "m.main()\n")
        return subprocess.Popen([sys.executable, "-B", str(driver), action, TOKEN, self.name, self.boot, digest,
                                 json.dumps(spec)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                env=dict(PATH="/usr/bin:/bin"))

    def receipt(self, index):
        with zipfile.ZipFile(self.path / ("receipt-%d.zip" % index)) as z:
            return json.loads(z.read("metrics.json")), z.read("attempt/cpu").decode()

    def test_two_slots_run_at_once_on_their_own_cpus_and_leave_their_own_receipts(self):
        digest = self.bundle(seconds=1.5)
        cpus = sorted(os.sched_getaffinity(0))
        if len(cpus) < 2:
            self.skipTest("one CPU")
        (self.path / "receipt-1.zip").write_bytes(b"left by an earlier task")
        for index in (0, 1):
            done = self.worker("general_slot_worker", "reserve", self.spec(index), digest)
            self.assertEqual((done.communicate()[0].strip(), done.returncode), (str(self.path), 0))
        procs = [self.worker("general_slot_worker", "run", self.spec(index), digest) for index in (0, 1)]
        deadline = time.monotonic() + 30
        while (not all((self.path / ("slot-%d" % i) / "bundle.zip").exists() for i in (0, 1))
               and time.monotonic() < deadline):
            time.sleep(.02)
        # Both run: each folder holds the one bundle by a hard link, and a third task in slot 0 is refused.
        self.assertTrue(all(os.path.samefile(self.path / "bundle.zip", self.path / ("slot-%d" % i) / "bundle.zip")
                            for i in (0, 1)))
        third = self.worker("general_slot_worker", "run", self.spec(0), digest)
        self.assertIn("BlockingIOError", third.communicate()[1])
        ends = [p.communicate() for p in procs]
        self.assertEqual([p.returncode for p in procs], [0, 0], ends)
        rows = [self.receipt(index) for index in (0, 1)]
        for index, (row, cpu) in enumerate(rows):
            self.assertNotIn("failure", row)
            self.assertEqual((row["task"], row["affinity"], cpu), ("t%d" % index, [cpus[index]], str([cpus[index]])))
            self.assertEqual(row["slot"]["index"], index)
            job.metrics(row, self.spec(index), dict(bundle=dict(sha256=digest), smoke=dict(task="-")))
        self.assertEqual(sorted(r["slot"]["neighbours"] for r, _ in rows), [1, 1])     # each saw the other reserved
        self.assertEqual(sorted(p.name for p in self.path.iterdir()), ["bundle.zip", "receipt-0.zip", "receipt-1.zip"])
        self.assertEqual(sorted(p.name for p in self.state.iterdir()), ["0.lock", "1.lock", "reserve.lock"])

    def test_a_slot_task_and_a_task_of_the_one_task_worker_never_share_a_board(self):
        digest = self.bundle(seconds=1.5)
        plain = dict(self.spec(0))
        del plain["slot"]
        done = self.worker("general_slot_worker", "reserve", self.spec(0), digest)
        self.assertEqual(done.wait(), 0)
        slot = self.worker("general_slot_worker", "run", self.spec(0), digest)
        deadline = time.monotonic() + 30
        while not (self.path / "slot-0").is_dir() and time.monotonic() < deadline:
            time.sleep(.02)
        refused = self.worker("general_worker", "run", plain, digest)
        self.assertIn("BlockingIOError", refused.communicate()[1])
        self.assertEqual(refused.returncode, 1)
        self.assertEqual((slot.communicate()[1], slot.returncode), ("", 0))
        # And the other way round: the one-task worker holds the whole board.
        one = self.worker("general_worker", "run", plain, digest)
        deadline = time.monotonic() + 30
        with (self.run_dir / str(os.getuid()) / "greybeard-batch.lock").open("a") as lock:
            while time.monotonic() < deadline:
                try:
                    fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    break
                fcntl.flock(lock, fcntl.LOCK_UN)
                time.sleep(.02)
        refused = self.worker("general_slot_worker", "reserve", self.spec(1), digest)
        refused.communicate()
        self.assertEqual(slots.REFUSED[refused.returncode], "board in use")
        self.assertEqual(one.wait(), 0)

    def test_a_task_that_fails_still_leaves_its_receipt_and_frees_its_slot(self):
        digest = self.bundle()
        spec = self.spec(2, exit_codes=[7])
        self.assertEqual(self.worker("general_slot_worker", "reserve", spec, digest).wait(), 0)
        done = self.worker("general_slot_worker", "run", spec, digest)
        self.assertEqual((done.communicate()[1], done.returncode), ("", 2))
        row, _ = self.receipt(2)
        self.assertEqual((row["failure"], row["reason"]), ("ValueError", "Exit status outside the declared codes"))
        self.assertFalse((self.path / "slot-2").exists() or (self.state / "2.json").exists())

    HOG = ("import time\nheld = bytearray(60 << 20)\ntime.sleep(3)\n"
           "import pathlib, sys\npathlib.Path(sys.argv[1], 'cpu').write_text('done')\n")

    def hog(self, **spec):
        with zipfile.ZipFile(self.path / "bundle.zip", "w") as z:
            z.writestr("run.py", self.HOG)
        digest = job.digest(self.path / "bundle.zip")
        spec = self.spec(0, peak=200, cost=210, **spec)
        self.assertEqual(self.worker("general_slot_worker", "reserve", spec, digest).wait(), 0)
        done = self.worker("general_slot_worker", "run", spec, digest)
        self.assertEqual(done.communicate()[1], "")
        with zipfile.ZipFile(self.path / "receipt-0.zip") as z:
            return spec, json.loads(z.read("metrics.json"))

    def test_a_task_past_its_measured_size_is_stopped_only_when_others_are_on_the_board(self):
        spec, row = self.hog(expect=30, stop=20)
        self.assertNotIn("failure", row)                                    # alone: its declared limit holds
        self.assertGreater(row["rss_kib"], 20 * 1024)
        self.assertGreaterEqual(row["slot"]["files_kib"], 0)
        self.assertIsNone(job.crowded(self.path / "receipt-0.zip", spec))
        self.note(1, cost_mib=10, pid=os.getpid())
        spec, row = self.hog(expect=30, stop=20)
        self.assertEqual((row["failure"], row["slot"]["crowded"]), ("ValueError", True))
        self.assertIn("measured memory", job.crowded(self.path / "receipt-0.zip", spec))
        self.assertIsNone(job.crowded(self.path / "receipt-0.zip", dict(spec, task="other")))
        spec, row = self.hog(exit_codes=[7])                                # any other failure beside others, too
        self.assertEqual((row["reason"], row["slot"]["crowded"]), ("Exit status outside the declared codes", True))
        spec, row = self.hog()                                              # not measured: no such stop
        self.assertNotIn("failure", row)

    def test_a_task_needs_its_bundle(self):
        done = self.worker("general_slot_worker", "run", self.spec(0), "0" * 64)
        self.assertIn("Unstaged", done.communicate()[1])


class Streamed(unittest.TestCase):
    """What general_slots.yml sends: the reviewed worker as text in BASE, then the slot worker."""

    def test_the_reviewed_worker_is_loaded_and_only_the_slot_worker_runs(self):
        reviewed = "\n".join((HERE / n).read_text().rstrip("\n") for n in ("power_window.py", "general_worker.py")) + "\n"
        text = "BASE = %s\n%s" % (json.dumps(reviewed), (HERE / "general_slot_worker.py").read_text())
        done = subprocess.run([sys.executable, "-I", "-B", "-", "reserve", TOKEN, "no-such-board", "b", "0" * 64, "{}"],
                              input=text, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 1)
        self.assertIn("Worker identity", done.stderr)       # the slot worker's main(), by the reviewed check()
        self.assertEqual(done.stdout, "")

    def test_the_play_is_general_yml_with_the_slot_worker_and_its_receipt(self):
        plain, play = ((HERE / n).read_text() for n in ("general.yml", "general_slots.yml"))
        self.assertIn("- name: " + flow.LAST_STEP, play)
        self.assertTrue(play.rstrip().endswith(plain.rstrip()[-120:]))     # the same last step, word for word
        for line in ("BASE = {{ reviewed | to_json }}", "/general_slot_worker.py') }}",
                     "/general_worker.py') }}", "/power_window.py') }}",
                     'receipt: "receipt-{{ assignments[inventory_hostname].slot.index | int }}.zip"'):
            self.assertIn(line, play)
        self.assertEqual(play.count("no_log: true"), plain.count("no_log: true") - 1)   # no probe step

    def test_the_two_files_agree_and_the_plain_worker_digest_does_not_cover_them(self):
        self.assertEqual(slots.MAX_SLOTS, job.MAX_SLOTS)
        self.assertIs(slots.base, general_worker)
        self.assertFalse(set(job.SLOT_FILES) & set(job.WORKER))
        self.assertTrue(set(job.SLOT_FILES) <= set(job.CODE))
        self.assertNotEqual(job.slot_worker_digest(), job.worker_digest())
        before = job.worker_digest(), job.slot_worker_digest()
        with tempfile.TemporaryDirectory() as tmp:
            for name in job.WORKER + job.SLOT_FILES:
                (Path(tmp) / name).write_bytes((HERE / name).read_bytes())
            (Path(tmp) / "general_slot_worker.py").write_text("changed\n")
            with patch.object(job, "HERE", Path(tmp)):
                self.assertEqual(job.worker_digest(), before[0])
                self.assertNotEqual(job.slot_worker_digest(), before[1])


ANSIBLE = os.environ.get("GREYBEARD_ANSIBLE") or next(
    (p for p in (str(manage.POOL / "venv/bin/ansible-playbook"), "/opt/greybeard-admin/venv/bin/ansible-playbook")
     if os.access(p, os.X_OK)), None) or shutil.which("ansible-playbook")


@unittest.skipUnless(ANSIBLE and os.getuid() != 0, "needs ansible-playbook and an unprivileged user")
class Play(unittest.TestCase):
    """general_slots.yml itself, twice at once against this machine: two waves, each with a task for one
    board. The slot worker is the real one. The reviewed worker is the real text with four lines after it
    that stand in for a Pi: the machine name, the health reading, /run/user and the request folder."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.token = os.urandom(16).hex()
        self.path = Path("/tmp/gb-general-" + self.token)       # A path the play's removal step accepts.
        self.addCleanup(shutil.rmtree, self.path, True)
        self.node = platform.node()
        (self.tmp / "run" / str(os.getuid())).mkdir(parents=True)
        book = self.tmp / "book"
        book.mkdir()
        for name in ("general_slots.yml", "general_slot_worker.py", "power_window.py"):
            shutil.copy(HERE / name, book / name)
        (book / "general_worker.py").write_text((HERE / "general_worker.py").read_text() + (
            "\nRUN = Path(%r)\nplatform.machine = lambda: 'aarch64'\n"
            "health = lambda: dict(flags='throttled=0x0', power=dict(uptime=1000.0), utc=0.0, temp=40000,\n"
            "                      available=600000, swap=0, carrier=1)\n"
            "def slot(token, cleanup):\n"
            "    path = Path('/tmp/gb-general-' + token)\n"
            "    path.mkdir(mode=0o700, exist_ok=True)\n"
            "    return path\n" % str(self.tmp / "run")))
        (book / "inventory").write_text("[workers]\n%s ansible_connection=local "
                                        "ansible_python_interpreter=/usr/bin/python3\n" % self.node)
        self.book = book
        self.bundle = self.tmp / "bundle.zip"
        with zipfile.ZipFile(self.bundle, "w") as z:
            z.writestr("run.py", Run.SCRIPT % 2)

    def wave(self, index):
        folder = self.tmp / ("wave-%d" % index)
        folder.mkdir()
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        row = dict(name=self.node, boot=boot, task="t%d" % index, key=job.key("t%d" % index),
                   argv=["/usr/bin/python3", "-I", "run.py", "../attempt"], exit_codes=[0], tolerate_power=False,
                   limits=dict(peak_ram_mib=64, scratch_mib=2, timeout_seconds=60, output_mib=1,
                               min_available_mib=128), slot=dict(index=index, cost_mib=70, bundle_mib=1))
        (folder / "plan").write_text(json.dumps(dict(ticket=self.token, artifact=job.digest(self.bundle),
                                                     bundle=str(self.bundle), action="reserve",
                                                     assignments={self.node: row})))
        env = dict(os.environ, ANSIBLE_NOCOLOR="1", ANSIBLE_HOME=str(self.tmp / "home"),
                   ANSIBLE_LOCAL_TEMP=str(self.tmp / "home/tmp"), ANSIBLE_CONFIG=str(HERE / "dispatch.cfg"))
        log = (folder / "log").open("wb")
        self.addCleanup(log.close)
        return folder, subprocess.Popen(
            [ANSIBLE, "-i", str(self.book / "inventory"), str(self.book / "general_slots.yml"),
             "-e", "@" + str(folder / "plan"), "-e", "evidence_dir=" + str(folder)],
            cwd=self.book, env=env, stdout=log, stderr=log)

    def test_two_waves_put_two_tasks_on_one_board_and_fetch_each_receipt(self):
        if len(os.sched_getaffinity(0)) < 2:
            self.skipTest("one CPU")
        waves = [self.wave(index) for index in (0, 1)]
        codes = [proc.wait(timeout=300) for _, proc in waves]
        logs = [(folder / "log").read_text(errors="replace") for folder, _ in waves]
        self.assertEqual(codes, [0, 0], logs)
        rows = []
        for index, (folder, _) in enumerate(waves):
            self.assertEqual(flow.ended(folder / "log"), {self.node})      # the last step, as general_flow reads it
            self.assertEqual(job.refused(folder), set())
            with zipfile.ZipFile(folder / (self.node + ".zip")) as z:
                rows.append(json.loads(z.read("metrics.json")))
            self.assertNotIn("failure", rows[-1])
            self.assertEqual((rows[-1]["task"], rows[-1]["slot"]["index"]), ("t%d" % index, index))
        self.assertNotEqual(rows[0]["affinity"], rows[1]["affinity"])
        # They overlapped: each ran two seconds, and one began before the other ended.
        self.assertLess(max(r["started"] for r in rows), min(r["finished"] for r in rows))
        left = sorted(p.name for p in self.path.iterdir() if not p.name.startswith("ansible"))
        self.assertEqual(left, ["bundle.zip"])                              # both receipts fetched and removed

    def test_a_board_that_refuses_at_the_first_step_reads_as_a_refusal(self):
        (self.tmp / "run" / str(os.getuid()) / "greybeard-batch.lock").touch()
        with (self.tmp / "run" / str(os.getuid()) / "greybeard-batch.lock").open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)           # as a task of the one-task worker holds the board
            folder, proc = self.wave(0)
            self.assertNotEqual(proc.wait(timeout=300), 0)
        self.assertEqual(job.refused(folder), {self.node})
        self.assertEqual(job.turned(folder / "log"), {self.node: "board in use"})     # and the log says why
        self.assertFalse((folder / (self.node + ".zip")).exists())

    def test_a_board_short_of_memory_says_so(self):
        # 600,000 KiB available: a neighbour owed 500 MiB leaves too little, so the board is full, not at fault.
        state = self.tmp / "run" / str(os.getuid()) / slots.STATE
        state.mkdir()
        (state / "1.json").write_text(json.dumps(dict(token="t", cost_kib=500 * 1024, folder="x",
                                                      utc=time.time(), pid=None)))
        folder, proc = self.wave(0)
        self.assertNotEqual(proc.wait(timeout=300), 0)
        self.assertEqual(job.refused(folder), {self.node})
        self.assertEqual(job.turned(folder / "log"), {self.node: "full"})


class TurnedAway(unittest.TestCase):
    """A board that refuses frees its slot when the log says so, not when its wave's other boards end."""
    LOG = ('TASK [Check live health, identity and the board\'s room for one more task] ***\n'
           'fatal: [b01]: FAILED! => {"censored": "the output has been hidden"}\n'
           'TASK [Say why the board turned the task away] ***\n'
           'fatal: [b01]: FAILED! => {"changed": false, "msg": "Board refused the task: %s"}\n'
           'TASK [Execute the task on one CPU] ***\nfatal: [b03]: FAILED! => {"msg": "other"}\n')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.wave = flow.Wave(self.folder, dict(b01="t1", b02="t2", b03="t3"))
        self.wave.plan = {n: dict(task=t) for n, t in self.wave.tasks.items()}
        self.left = []
        self.wave.shrink = self.left.append
        self.calls = []
        self.flow = types.SimpleNamespace(
            lock=threading.RLock(), cap={}, cooldown={}, root=Path("request"), spec=None, clock=lambda: 1000,
            used=set(), silent={}, load=lambda: collections.Counter(b01=self.held),
            account=lambda board, row, why, refused=False: (self.calls.append((board, row["task"], why, refused)),
                                                            self.flow.cooldown.update({board: 1300})))

    def turn(self, why, held):
        self.held = held
        (self.folder / "log").write_text(self.LOG % why)
        with patch.object(job, "write_budget", side_effect=lambda tasks, spec: sorted(tasks)), patch("builtins.print"):
            flow.Flow.turn_away(self.flow, self.wave)

    def test_the_log_names_the_board_and_the_reason(self):
        self.assertEqual(job.turned(self.folder / "log"), {})
        (self.folder / "log").write_text(self.LOG % "slot in use")
        self.assertEqual(job.turned(self.folder / "log"), {"b01": "slot in use"})

    def test_a_full_board_is_free_at_once_and_holds_nothing_against_the_task(self):
        self.turn("full", 3)
        self.assertEqual(self.wave.busy(), {"b02", "b03"})
        self.assertEqual((self.calls, self.flow.cooldown, self.left), ([], {}, [["b02", "b03"]]))
        self.assertEqual(self.flow.cap, {"b01": (3, 1000 + flow.FULL_WAIT)})
        self.turn("full", 2)                                    # read again on the next tick: counted once
        self.assertEqual(self.flow.cap["b01"][0], 3)

    def test_a_slot_still_in_use_on_a_board_without_a_task_waits_a_minute(self):
        self.turn("slot in use", 0)
        self.assertEqual((self.calls, self.flow.cooldown), ([], {"b01": 1000 + flow.AUDIT_COOLDOWN}))

    def test_any_other_refusal_frees_the_slot_and_cools_the_board(self):
        for why, held in (("health", 0), ("board in use", 0), ("memory", 0)):
            with self.subTest(why):
                self.setUp()
                self.turn(why, held)
                self.assertEqual(self.wave.busy(), {"b02", "b03"})
                self.assertEqual((self.flow.cap, self.flow.cooldown), ({}, {"b01": 1300}))
                self.assertEqual(self.calls, [("b01", "t1", None, True)])

    def test_the_ledger_says_full_and_counts_neither_an_attempt_nor_a_refusal(self):
        for why, full in (("full", True), ("slot in use", True), ("memory", False)):
            with self.subTest(why):
                rows = {"b01": dict(task="t1", key="k", limits={})}
                (self.folder / "plan").write_text(json.dumps(dict(assignments=rows)))
                (self.folder / "log").write_text(self.LOG % why + "b01 : ok=0 changed=0 unreachable=0 failed=1\n")
                with patch.object(job, "arch", return_value=job.ARM64):
                    out = job.reconcile_wave(self.folder, self.folder, None, None)
                self.assertEqual((out["lost"], out.get("full"), out["refused"]),
                                 (["b01"], ["b01"], []) if full else ([], None, ["b01"]))
                attempts, previous, _, refusals, _ = job.tally([self.folder])
                self.assertEqual((attempts["t1"], refusals["t1"], previous["t1"]),
                                 (0, 0, set()) if full else (0, 1, {"b01"}))


class LostContact(unittest.TestCase):
    """One loss of contact takes four tasks in four waves and counts once; the next one counts again."""

    def test_in_the_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            folders = []
            for number, (planned, found) in enumerate(((10, 100), (20, 101), (30, 102), (40, 103), (200, 300))):
                folder = Path(tmp) / ("wave-%04d" % number)
                folder.mkdir()
                (folder / "plan").write_text(json.dumps(dict(assignments=dict(
                    b01=dict(task="t%d" % number, key="k", limits={})))))
                os.utime(folder / "plan", (planned, planned))
                (folder / "checked").write_text(json.dumps(dict(
                    lost=["b01"], unreachable=["b01"], refused=[], failed={}, verified=[], utc=found)))
                folders.append(folder)
            for upto, count in ((4, 1), (5, 2)):
                silent, dirty = collections.Counter(), set()
                job.tally(folders[:upto], board_state=(silent, dirty))
                self.assertEqual((silent["b01"], dirty), (count, {"b01"}))

    def test_in_the_dispatch(self):
        now = [0]
        this = types.SimpleNamespace(silent=collections.Counter(), lost_at={}, root=Path("r"), clock=lambda: now[0])
        for started, found in ((10, 100), (20, 101), (30, 102), (40, 103)):
            now[0] = found
            flow.Flow.lose(this, "b01", types.SimpleNamespace(started=started))
        self.assertEqual(this.silent["b01"], 1)
        now[0] = 300
        flow.Flow.lose(this, "b01", types.SimpleNamespace(started=200))
        self.assertEqual(this.silent["b01"], 2)


class Measured(unittest.TestCase):
    """What one task takes, from receipts."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pool = Path(tmp.name)
        patcher = patch.object(job, "POOL", self.pool)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.spec = dict(resources=dict(peak_ram_mib=400, scratch_mib=64, timeout_seconds=60, output_mib=1,
                                        min_available_mib=500), bundle=dict(sha256="B"),
                         tasks=[dict(id="t%d" % i, group="g" if i < 60 else "h") for i in range(70)])

    def folder(self, number, status, rows, worker="W", bundle="B", pin="P", workload=NAME, **more):
        name = "%019d-aaaaaaaaaaaa" % number
        (self.pool / "requests" / name).mkdir(parents=True)
        (self.pool / "requests" / name / "job").write_text(json.dumps(dict(
            runner="general", workload=workload, status=status, **more)))
        root = self.pool / "jobs" / (name + "-1")
        (root / "accepted").mkdir(parents=True)
        (root / "context").write_text(json.dumps(dict(manifest=pin, bundle=bundle, worker=worker)))
        for task, row in rows.items():
            with zipfile.ZipFile(root / "accepted" / (job.key(task) + ".zip"), "w") as z:
                z.writestr("metrics.json", json.dumps(row))
        return root

    def memory(self, worker="W", root=None):
        return measured.Memory(NAME, "P", self.spec, root or self.pool / "jobs" / "none", 10, worker)

    @staticmethod
    def row(mib, files=None, fell=None):
        out = dict(rss_kib=mib * 1024, samples=[dict(available=700 * 1024), dict(available=(700 - (fell or 0)) * 1024)])
        return out if files is None else dict(out, slot=dict(index=0, neighbours=2, files_kib=files * 1024))

    def test_the_figure_of_a_receipt(self):
        self.assertEqual(measured.taken(self.row(100, files=30), 10, 64), (100 * 1024, 30 * 1024))
        self.assertEqual(measured.taken(self.row(100, fell=130), 10, 64), (100 * 1024, 20 * 1024))
        self.assertEqual(measured.taken(self.row(100, fell=600), 10, 64), (100 * 1024, 64 * 1024))   # not the task's
        self.assertEqual(measured.taken(self.row(100), 10, 64), (100 * 1024, 10 * 1024))
        self.assertIsNone(measured.taken(dict(samples=[]), 10, 64))

    def test_a_task_seen_before_has_its_largest_with_a_margin_and_a_new_job_has_none(self):
        self.assertIsNone(self.memory().figure(self.spec["tasks"][0]))
        self.folder(1, "completed", dict(t0=self.row(100)))
        self.folder(2, "interrupted", dict(t0=self.row(120, files=20)))
        self.folder(3, "completed", dict(t0=self.row(390)), pin="other")
        self.folder(4, "completed", dict(t0=self.row(390)), bundle="other")
        self.folder(5, "running", dict(t0=self.row(390)))
        memory = self.memory()
        self.assertEqual(memory.figure(self.spec["tasks"][0]), (149, 22))       # 120 * 1.1 + 1 + 16; 10 + 11 + 1
        self.assertIsNone(memory.figure(self.spec["tasks"][1]))                 # one task does not speak for a group

    def test_the_declared_limits_bound_a_figure(self):
        self.folder(1, "completed", dict(t0=self.row(399, files=74)))
        self.assertEqual(self.memory().figure(self.spec["tasks"][0]), (400, 74))

    def test_enough_of_a_group_speaks_for_the_rest_of_it_only(self):
        rows = {"t%d" % i: self.row(50 + i) for i in range(measured.GROUP_MIN)}
        memory = self.memory()
        for task, row in list(rows.items())[:-1]:
            memory.add(job.key(task), row)
            memory.add(job.key(task), row)                                      # the same task twice is one task
        self.assertIsNone(memory.figure(self.spec["tasks"][50]))
        memory.add(job.key("t39"), rows["t39"])
        self.assertEqual(memory.figure(self.spec["tasks"][50])[0], int(89 * 1.25) + 1 + 16)
        self.assertIsNone(memory.figure(self.spec["tasks"][65]))

    def test_an_ended_request_is_read_once_and_this_request_every_time(self):
        self.folder(1, "completed", dict(t0=self.row(100)))
        first = self.memory().figure(self.spec["tasks"][0])
        mine = self.folder(2, "running", dict(t1=self.row(60)))
        with patch.object(measured, "receipts", side_effect=measured.receipts) as read:
            memory = self.memory(root=mine)
        self.assertEqual([call.args[0] for call in read.call_args_list], [mine])
        self.assertEqual(memory.figure(self.spec["tasks"][0]), first)
        self.assertIsNotNone(memory.figure(self.spec["tasks"][1]))
        cache = self.pool / "measured" / "P.json"
        cache.write_text("{")
        self.assertEqual(self.memory().figure(self.spec["tasks"][0]), first)    # a broken cache is made again

    def test_a_damaged_receipt_or_an_unwritable_cache_never_stops_a_request(self):
        root = self.folder(1, "completed", dict(t0=self.row(100), t1=self.row(70)))
        file = root / "accepted" / (job.key("t0") + ".zip")
        with patch.object(measured.zipfile.ZipFile, "read", side_effect=measured.zlib.error("bad")):
            self.assertIsNone(self.memory().figure(self.spec["tasks"][1]))
        shutil.rmtree(self.pool / "measured")
        file.write_bytes(b"PK")
        with patch.object(measured.inventory, "atomic", side_effect=OSError("full")), patch("builtins.print") as said:
            self.assertIsNotNone(self.memory().figure(self.spec["tasks"][1]))
        self.assertIn("Measured memory not read", said.call_args.args)

    def test_proven_is_a_clean_pass_of_this_build_under_this_worker_code(self):
        self.folder(1, "interrupted", {})
        self.folder(2, "completed", {}, failed_tasks=1)
        self.folder(3, "completed", {}, worker="old")
        self.folder(4, "completed", {}, bundle="other")
        credited = self.folder(6, "completed", {})
        (credited / "carried").write_text(json.dumps(dict(tasks={"k": "other"})))
        self.assertFalse(self.memory().proven)
        self.folder(5, "completed", {}, soak=True)
        self.assertTrue(self.memory().proven)
        self.assertTrue(self.memory().proven)       # also when the cache has every folder
        self.assertEqual([job.ramp_size(0, 300, p) for p in (False, True)], [1, 300])


class Rules(unittest.TestCase):
    def test_the_controller_and_the_board_have_the_same_figures(self):
        self.assertEqual((job.MAX_SLOTS, job.SLOT_OVERHEAD, job.SLOT_RESERVE, flow.CLEAN),
                         (slots.MAX_SLOTS, slots.OVERHEAD, slots.RESERVE, slots.CLEAN))
        self.assertTrue(set(job.NO_ROOM) <= set(slots.REFUSED.values()))
        self.assertIn("measured.py", job.CODE)

    def test_the_cost_of_one_more_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "b.zip"
            with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr("a", b"\0" * (3 * job.MIB + 1))
            self.assertEqual(job.unpacked_mib(bundle), 4)
        self.assertEqual(job.slot_cost(dict(peak_ram_mib=128, scratch_mib=8), 4), 140)

    def test_who_must_be_alone(self):
        self.assertFalse(job.alone("a/b", {}, {}))
        self.assertTrue(job.alone("a/b", dict(alone=True), {}))
        self.assertTrue(job.alone("a/b", dict(network="loopback"), {}))
        self.assertTrue(job.alone("a/b", {}, dict(network="loopback")))
        self.assertTrue(job.alone("cluster/flops-arm64", {}, {}))
        self.assertTrue(job.ALONE <= set(job.REGISTRY))

    def test_the_job_file_may_say_alone_true_and_nothing_else(self):
        spec = issue1_shaped()
        self.assertTrue(job.load(dump(dict(spec, alone=True)))["alone"])
        for bad in (False, "true", 1, None):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "alone is true"):
                job.load(dump(dict(spec, alone=bad)))

    def test_both_ways_of_running_a_task_credit_each_other_on_a_pi_only(self):
        self.assertEqual(job.worker_digests({}), {job.worker_digest(), job.slot_worker_digest()})
        x86 = dict(target=dict(architecture=job.X86))
        self.assertEqual(job.worker_digests(x86), {job.worker_digest(job.X86)})


class SlotCase(Case):
    """test_general_flow's request, with a play that lets a board run several tasks and records how many."""
    available = 800000

    def setUp(self):
        super().setUp()
        self.switch = job.POOL / job.ONE_TASK
        self.flags = {}                     # board -> its firmware reading
        self.crowds = set()                 # tasks their board stops for the sake of its others, while it has any
        self.plays, self.folders, self.most, self.now = [], [], {}, {}
        self.beside = {}                    # task -> the tasks that were on its board with it
        self.full, self.turned = {}, []     # full: {board: tasks it has memory for}; turned: (board, tasks there)
        self.hooks.state = lambda: {n: (self.status.get(n, "ready"), dict(boot="boot-" + n, available=self.available,
                                     flags=self.flags.get(n, "throttled=0x0")))
                                    for n in self.boards}
        self.hooks.facts = lambda n: dict(available=self.available)
        patcher = patch.object(manage, "play", self.slot_play)
        patcher.start()
        self.addCleanup(patcher.stop)

    def slot_play(self, what, names, folder, extra, halt=None):
        if what == "general_stop":
            return {n: 1 for n in names}
        plan = json.loads((folder / "plan").read_bytes())
        if plan["action"] == "cleanup":
            return names
        self.plays.append((what, plan))
        self.folders.append(folder.name)
        rows, away = dict(plan["assignments"]), []
        with self.lock:
            for name, row in list(rows.items()):
                held = self.now.setdefault(name, {})
                if len(held) >= self.full.get(name, 9):     # The board's reserve step: no memory for one more.
                    self.turned.append((name, len(held)))
                    away.append(rows.pop(name))
                    with (folder / "log").open("a") as log:
                        log.write('TASK [Say why the board turned the task away] ***\nfatal: [%s]: FAILED! => '
                                  '{"changed": false, "msg": "Board refused the task: %s"}\n'
                                  % (name, "full" if held else "memory"))
                    continue
                index = row["slot"]["index"] if "slot" in row else None
                assert index not in held, "two tasks in one slot of " + name
                held[index] = row["task"]
                self.most[name] = max(self.most.get(name, 0), len(held))
                self.beside.setdefault(row["task"], set()).update(t for t in held.values() if t != row["task"])
                for other in held.values():
                    if other != row["task"]:
                        self.beside[other].add(row["task"])
        ends = {n: time.monotonic() + self.seconds.get(r["task"], self.default) for n, r in rows.items()}
        left = dict(rows)
        while left:
            for name in [n for n in left if time.monotonic() >= ends[n]]:
                row = left.pop(name)
                with self.lock:
                    del self.now[name][row["slot"]["index"] if "slot" in row else None]
                if row["task"] in self.crowds and self.beside[row["task"]] and not row["slot"].get("alone"):
                    self.stopped_receipt(folder, name, row)
                else:
                    self.receipt(plan, folder, name, row)
            time.sleep(.005)
        with self.lock, (folder / "log").open("a") as log:
            for row in away:
                log.write("%s : ok=0 changed=0 unreachable=0 failed=1 skipped=0 rescued=0 ignored=0\n" % row["name"])
        return names

    def stopped_receipt(self, folder, name, row):
        metrics = dict(name=name, boot=row["boot"], task=row["task"], key=row["key"], failure="ValueError",
                       reason="Health", slot=dict(index=row["slot"]["index"], neighbours=1, crowded=True))
        with zipfile.ZipFile(folder / (name + ".zip"), "w") as z:
            z.writestr("metrics.json", json.dumps(metrics))

    def rows(self):
        return [row for _, plan in self.plays for row in plan["assignments"].values()]


class Dispatch(SlotCase):
    tasks = 60
    boards_count = 6

    def setUp(self):
        super().setUp()
        self.default = .08
        self.cost = job.slot_cost(self.spec["resources"], job.unpacked_mib(self.bundle))
        self.packed = -(-self.bundle.stat().st_size // job.MIB)
        self.memory_for(4)

    def memory_for(self, tasks, each=None):
        each = self.cost if each is None else each
        self.available = (job.SLOT_RESERVE + self.packed + tasks * (each + job.SLOT_OVERHEAD)) * 1024
        self.assertGreaterEqual(self.available, self.spec["resources"]["min_available_mib"] * 1024)

    def test_every_board_takes_as_many_tasks_as_their_declared_memory_allows(self):
        for fits in (1, 2, 4):
            with self.subTest(fits), patch.object(measured, "GROUP_MIN", 10 ** 6):
                self.setUp()
                self.memory_for(fits)
                self.default = .4       # Long enough for the waves to overlap.
                self.assertEqual(self.submit()["accepted"], self.tasks)
                self.assertEqual(max(self.most.values()), fits)
                self.assertEqual({what for what, _ in self.plays}, {"general_slots"})
                self.assertEqual(self.read(self.folder / "context")["worker"], job.slot_worker_digest())
                self.assertEqual({row["slot"]["cost_mib"] for row in self.rows()}, {self.cost})
                self.assertFalse(any("expect_mib" in row["slot"] or "alone" in row["slot"] for row in self.rows()))
                self.assertEqual({row["slot"]["index"] for row in self.rows()}, set(range(fits)))
                self.assertEqual(sorted(row["task"] for row in self.rows()), sorted(self.ids))     # each task once

    def test_the_operators_switch_gives_every_board_one_task_of_the_plain_worker(self):
        self.switch.touch()
        self.assertEqual(self.submit()["accepted"], self.tasks)
        self.assertEqual((set(self.most.values()), {what for what, _ in self.plays}), ({1}, {"general"}))
        self.assertFalse(any("slot" in row for row in self.rows()))
        self.assertEqual(self.read(self.folder / "context")["worker"], job.worker_digest())

    def test_the_switch_set_mid_request_ends_the_extra_tasks_and_not_the_request(self):
        seen = []
        real = self.slot_play

        def play(what, names, folder, extra, halt=None):
            if what == "general_slots" and max(self.most.values(), default=0) > 1 and not self.switch.exists():
                self.switch.touch()
                seen.append(folder.name)
            return real(what, names, folder, extra, halt)
        with patch.object(manage, "play", play):
            self.assertEqual(self.submit()["accepted"], self.tasks)
        self.assertTrue(seen)
        # Waves planned well after the switch: those planned before it may still have been starting.
        late = [plan for (_, plan), name in zip(self.plays, self.folders)
                if name > "wave-%04d" % (int(seen[0][5:]) + 5)]
        self.assertEqual({row["slot"]["index"] for plan in late for row in plan["assignments"].values()} - {0}, set())
        self.assertEqual({what for what, _ in self.plays}, {"general_slots"})     # still the slot worker

    def test_the_switch_can_name_the_boards_that_still_take_several(self):
        self.memory_for(4)
        self.default = .4
        self.switch.write_text(self.boards[0] + "\n" + self.boards[1] + "\n")
        self.assertEqual(self.submit()["accepted"], self.tasks)
        self.assertEqual({n for n, most in self.most.items() if most > 1}, set(self.boards[:2]))
        self.assertEqual({what for what, _ in self.plays}, {"general_slots"})
        self.assertFalse(job.one_task())
        self.switch.write_bytes(b"\xff")
        self.assertTrue(job.one_task())             # What cannot be read turns sharing off.

    def test_a_board_with_a_power_flag_runs_one_task(self):
        self.flags = dict(b01="throttled=0x50000", b02="throttled=0x10000")
        self.assertEqual(self.submit()["accepted"], self.tasks)
        self.assertEqual((self.most["b01"], self.most["b02"]), (1, 1))
        self.assertGreater(max(self.most.values()), 1)

    def test_a_board_that_says_it_is_full_keeps_its_tasks_and_is_asked_once(self):
        self.full = dict(b01=2)
        with patch("builtins.print") as said:
            self.assertEqual(self.submit()["accepted"], self.tasks)
        self.assertEqual(self.most["b01"], 2)
        self.assertEqual(self.turned, [("b01", 2)])         # one refusal, and no third task offered again
        self.assertIn(("Board refused", FOLDER, "b01", "full", "with", 2, "tasks"),
                      [call.args for call in said.call_args_list])
        self.assertFalse(any(self.read(f / "checked")["refused"] for f in self.waves()))

    def test_full_boards_do_not_make_a_wave_a_failed_one(self):
        # A proven build, few results yet: a second task on ten boards that are full, and two that really fail.
        self.boards = ["b%02d" % i for i in range(12)]
        self.full = {n: 1 for n in self.boards[:10]}
        self.default = .3
        self.bad = set(self.ids[23:25])      # They fall to b10 and b11.
        real = measured.Memory.load

        def load(self, *args):
            real(self, *args)
            self.proven = True
        with patch.object(measured.Memory, "load", load), patch.object(job, "FAIL_WINDOW", 100), \
                patch.object(job, "systemic", return_value=False), patch.object(job, "fail_limit", return_value=100), \
                patch.object(flow, "FAIL_STREAK", 100), patch("builtins.print"):
            out = self.submit()
        self.assertEqual((out["accepted"], set(out["failed_tasks"])), (self.tasks - 2, self.bad))
        first = next(f for f in self.waves() if self.read(f / "checked").get("full"))
        self.assertEqual(len(self.read(first / "checked")["full"]), 10)

    def test_a_broken_build_past_the_ramp_stops_before_its_backlog_is_through(self):
        # Every failure beside another task is crowded and counts nothing. Sharing stops, and then they count.
        self.memory_for(4)
        self.default = .3
        self.bad = self.crowds = set(self.ids[1:])
        real = measured.Memory.load

        def load(self, *args):
            real(self, *args)
            self.proven = True
        with patch.object(measured.Memory, "load", load), patch("builtins.print") as said:
            with self.assertRaises((ValueError, job.InvalidEvidence)):
                self.submit()
        self.assertTrue(any("One task per board for now" in c.args for c in said.call_args_list))
        tried = {task for _, task, *_ in self.runs}
        self.assertLess(len(tried), self.tasks)

    def test_a_board_with_no_task_that_refuses_waits_like_any_other(self):
        self.full = dict(b01=0)
        self.assertEqual(self.submit()["accepted"], self.tasks)
        self.assertEqual(self.turned, [("b01", 0)])
        self.assertNotIn("b01", self.most)

    def test_measured_memory_lets_more_tasks_on_a_board_and_the_limits_stay(self):
        # receipt(): 1000 KiB resident. The first GROUP_MIN receipts are measured, the rest follow their figure.
        self.default = .5
        self.memory_for(1)
        with patch.object(measured, "GROUP_MIN", 10):
            self.assertEqual(self.submit()["accepted"], self.tasks)
        told = [row for row in self.rows() if "expect_mib" in row["slot"]]
        self.assertTrue(told)
        self.assertTrue(all(row["slot"]["stop_mib"] < row["slot"]["expect_mib"] < row["slot"]["cost_mib"] for row in told))
        self.assertIn(max(self.most.values()), (2, 3, 4))       # One by the declared memory; how many overlap is timing.
        self.assertEqual({json.dumps(row["limits"], sort_keys=True) for row in self.rows()},
                         {json.dumps(job.task_limits(self.spec, self.spec["tasks"][0]), sort_keys=True)})

    def test_a_task_stopped_on_a_shared_board_costs_no_attempt_and_runs_alone_next(self):
        self.crowds = set(self.ids[30:33])
        with patch("builtins.print"):
            out = self.submit()
        self.assertEqual((out["accepted"], out["failed_attempts"]), (self.tasks, 0))
        for task in self.crowds:
            mine = [row for row in self.rows() if row["task"] == task]
            self.assertEqual([bool(row["slot"].get("alone")) for row in mine], [False, True], task)
        checked = [self.read(f / "checked") for f in self.waves()]
        self.assertEqual(sum(len(c.get("crowded", ())) for c in checked), 3)
        self.assertFalse(any(c["failed"] for c in checked))
        again = flow.Flow(NAME, job.REGISTRY[NAME], self.spec, self.folder, self.bundle, self.waves(), self.hooks,
                          self.audit, self.slot_play)
        self.assertEqual(again.crowded, self.crowds)        # a restart reads it from the ledger

    def test_a_job_that_must_be_alone_never_shares_a_board(self):
        with patch.object(job, "ALONE", frozenset({NAME})):
            self.assertEqual(self.submit()["accepted"], self.tasks)
        self.assertEqual(set(self.most.values()), {1})
        self.assertTrue(all(row["slot"]["alone"] for row in self.rows()))

    def test_a_task_that_must_be_alone_among_others_has_a_board_of_its_own(self):
        own = set(self.ids[25:30])
        with patch.object(job, "alone", side_effect=lambda name, spec, task: task["id"] in own):
            self.assertEqual(self.submit()["accepted"], self.tasks)
        self.assertTrue(all(not self.beside[task] for task in own))
        self.assertGreater(max(self.most.values()), 1)

    def test_a_proven_build_goes_everywhere_after_its_smoke_task(self):
        real = measured.Memory.load

        def load(self, *args):
            real(self, *args)
            self.proven = True
        with patch.object(measured.Memory, "load", load):
            self.assertEqual(self.submit()["accepted"], self.tasks)
        sizes = [len(plan["assignments"]) for _, plan in self.plays]
        smoke = self.spec["smoke"]["boards"]
        self.assertEqual(sizes[:smoke + 1], [1] * smoke + [self.boards_count])

    def test_a_chore_takes_a_board_only_when_it_has_no_task(self):
        self.default = .3
        took = []

        def chores(busy, claim, unclaim):
            for name in ("b01",):
                if claim(name):
                    with self.lock:
                        took.append(dict(self.now.get(name, {})))
                    unclaim(name)
        self.hooks.chores = chores
        with patch.object(flow, "CHORES_EVERY", .01):
            self.submit()
        self.assertTrue(all(not held for held in took))

    def test_a_request_dispatched_wave_by_wave_runs_the_plain_worker(self):
        job.submit({n: ("ready", dict(boot="boot-" + n, available=800000)) for n in self.boards}, self.audit, FOLDER, NAME)
        self.assertEqual({what for what, _ in self.plays}, {"general"})


if __name__ == "__main__":
    unittest.main()
